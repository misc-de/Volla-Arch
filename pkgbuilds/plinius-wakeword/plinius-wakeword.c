// plinius-wakeword: "Hey Plinius" starts the voice assistant, as its button does.
//
// The words are set in GNOME Settings > AI > Wake Word (org.plinius.wakeword phrase). "Hey
// Plinius" is the packaged keywords.txt, tuned on the phone (also heard as "Hey Plenius"). Other
// words are split here into the model's pieces as sentencepiece does (the most probable split by
// the pieces' log probabilities in pieces.txt, as tools/kws-tokens.py makes them): letters only,
// upper case, umlauts as AE, OE, UE, other accents without them. Words that cannot be split fall
// back to "Hey Plinius". A new phrase loads the spotter anew at the next listening.
//
// Off unless switched on in GNOME Settings > AI (org.plinius.wakeword enabled). Even then the
// microphone is open only while the phone is awake anyway, so the word costs no standby:
//
//   - the screen is on (plinius-mce, com.nokia.mce: display_status_ind),
//   - or the phone charges (UPower: OnBattery false),
//   - or a car kit is connected over Bluetooth (BlueZ: a connected device of class car audio).
//
// It pauses during a call (Calls has a call object), while the assistant itself listens or
// answers (org.plinius.Assistant1 State other than "idle") and when the assistant is not running.
// While listening it holds a logind "sleep" inhibitor: with the screen off, at the charger or in
// the car, plinius-suspend then leaves the phone awake and names this service as the reason.
//
// Recognition: sherpa-onnx keyword spotting with a small streaming zipformer (about 5 MB,
// plinius-wakeword's own model directory), on 16 kHz mono float samples from pw-record on the
// phone's microphone. Nothing is recorded or kept: the samples go to the spotter and are gone.
// The spotter is loaded at the first listening and kept (about 20 MB). After the word the
// microphone closes, the assistant gets Press() and has it to itself; listening starts again once
// the assistant is idle (at the earliest AFTER_WORD_MS later). With the screen off (charging, in the
// car) the word turns it on first (Phosh's org.gnome.ScreenSaver SetActive false; the phone stays
// locked), so that the light at the notch shows that the assistant listens, as after the button.
//
// Usage: plinius-wakeword (a user unit of the graphical session)
// SPDX-License-Identifier: MIT
#include <errno.h>
#include <gio/gio.h>
#include <gio/gunixfdlist.h>
#include <glib-unix.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>
#include <sherpa-onnx/c-api/c-api.h>

#define SCHEMA "org.plinius.wakeword"
#define KEY "enabled"
#define KEY_PHRASE "phrase"

#define MODEL_DIR "/usr/share/plinius-wakeword"
#define SAMPLE_RATE 16000
// The packaged words, tuned: used as keywords.txt has them
#define DEFAULT_WORDS "HEY PLINIUS"
// Other words: bonus and threshold as for the packaged ones
#define WORDS_TUNING ":1.5 #0.12"
// sentencepiece's mark of a word's start, and the longest piece in bytes
#define WORD_START "\xe2\x96\x81"
#define LONGEST_PIECE 40
// The phone's microphone: the source audio-hal-bridge makes of the HAL's input. Never a
// headset's: that would switch it from music to hands-free for as long as the word is listened for
#define MICROPHONE "hal_input"
// 100 ms of float samples per read
#define READ_BYTES (SAMPLE_RATE / 10 * (int)sizeof(float))
// After the word: the assistant takes the microphone; no listening before this, then not before
// it is idle again
#define AFTER_WORD_MS 3000
// pw-record ended by itself: started again after this
#define RESTART_S 5

#define ASSISTANT_NAME "org.plinius.Assistant1"
#define ASSISTANT_PATH "/org/plinius/Assistant1"
#define CALLS_NAME "org.gnome.Calls"
#define CALLS_PATH "/org/gnome/Calls"
#define CALLS_CALL "org.gnome.Calls.Call"
#define MCE_NAME "com.nokia.mce"
#define UPOWER_NAME "org.freedesktop.UPower"
#define UPOWER_PATH "/org/freedesktop/UPower"
#define BLUEZ_NAME "org.bluez"
#define BLUEZ_DEVICE "org.bluez.Device1"
#define SCREENSAVER_NAME "org.gnome.ScreenSaver"
#define SCREENSAVER_PATH "/org/gnome/ScreenSaver"
#define PROPERTIES "org.freedesktop.DBus.Properties"
#define OBJECT_MANAGER "org.freedesktop.DBus.ObjectManager"
// Class of Device: major class audio/video (0x04), minor class car audio (0x08)
#define COD_MASK 0x1ffc
#define COD_CAR_AUDIO 0x0420

static struct {
	GSettings *settings;
	GDBusConnection *session, *system;
	gboolean enabled;	// the switch in Settings
	gboolean assistant;	// the assistant is on the bus
	gboolean assistant_idle;
	gboolean in_call;
	gboolean display_on;
	gboolean charging;
	gboolean car;
	gboolean broken;	// the model did not load: nothing to listen with
	char *words;		// what the spotter listens for (DEFAULT_WORDS: the packaged keywords)
	guint after_word;	// AFTER_WORD_MS after the word
	guint restart;		// RESTART_S after pw-record ended by itself
	const SherpaOnnxKeywordSpotter *spotter;
	const SherpaOnnxOnlineStream *stream;
	GSubprocess *recorder;	// pw-record, while listening
	GCancellable *cancel;
	char buf[READ_BYTES];
	gsize have;		// bytes in buf not yet fed (part of a sample)
	int inhibitor;		// logind's sleep inhibitor, -1: none
	const char *said;	// the state last logged
	GMainLoop *loop;
} st = { .assistant_idle = TRUE, .display_on = TRUE, .inhibitor = -1 };

static void update(void);

// Why it listens, or NULL with *why_not set
static const char *listen_reason(const char **why_not)
{
	*why_not = !st.enabled ? "switched off"
		 : st.broken ? "no model"
		 : !st.assistant ? "the assistant is not running"
		 : !st.assistant_idle ? "the assistant has the microphone"
		 : st.in_call ? "a call"
		 : st.after_word ? "just heard"
		 : NULL;
	if (*why_not)
		return NULL;
	if (st.display_on)
		return "the screen is on";
	if (st.charging)
		return "charging";
	if (st.car)
		return "a car kit is connected";
	*why_not = "the phone may sleep";
	return NULL;
}

// --- the words ---------------------------------------------------------------------------------

static void add_letters(GString *word, GPtrArray *words, const char *text)
{
	for (const char *p = text; *p; p++) {
		if (g_ascii_isalpha(*p) || (*p == '\'' && word->len > 0)) {
			g_string_append_c(word, g_ascii_toupper(*p));
			continue;
		}
		// Anything else ends the word; a trailing apostrophe is no letter
		while (word->len > 0 && word->str[word->len - 1] == '\'')
			g_string_truncate(word, word->len - 1);
		if (word->len > 0)
			g_ptr_array_add(words, g_strdup(word->str));
		g_string_truncate(word, 0);
	}
}

// The phrase as the model's words: upper case letters, umlauts as AE, OE, UE, ß as SS, other
// letters without their accents; spaces, hyphens, digits and signs part the words. NULL if no
// letter is left. Settings (cc-ai-panel.c) takes a phrase by the same rules.
static char *phrase_words(const char *phrase)
{
	g_autoptr(GPtrArray) words = g_ptr_array_new_with_free_func(g_free);
	g_autoptr(GString) word = g_string_new(NULL);
	for (const char *p = phrase; *p; p = g_utf8_next_char(p)) {
		gunichar c = g_unichar_toupper(g_utf8_get_char(p));
		char one[8] = { 0 };
		g_autofree char *ascii = NULL;
		switch (c) {
		case 0xc4: add_letters(word, words, "AE"); continue;	// Ä
		case 0xd6: add_letters(word, words, "OE"); continue;	// Ö
		case 0xdc: add_letters(word, words, "UE"); continue;	// Ü
		case 0xdf: case 0x1e9e: add_letters(word, words, "SS"); continue;	// ß, ẞ
		}
		g_unichar_to_utf8(c, one);
		ascii = g_str_to_ascii(one, "C");
		// A letter that has no plain form ("?"), a digit or a sign parts the words like a space
		add_letters(word, words, g_ascii_isalpha(ascii[0]) || ascii[0] == '\'' ? ascii : " ");
	}
	add_letters(word, words, " ");
	if (words->len == 0)
		return NULL;
	g_ptr_array_add(words, NULL);
	return g_strjoinv(" ", (char **)words->pdata);
}

// pieces.txt: "PIECE<TAB>LOG PROBABILITY" per line
static GHashTable *load_pieces(const char *path)
{
	g_autofree char *text = NULL;
	g_autoptr(GError) error = NULL;
	if (!g_file_get_contents(path, &text, NULL, &error)) {
		g_warning("%s", error->message);
		return NULL;
	}
	GHashTable *pieces = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
	g_auto(GStrv) lines = g_strsplit(text, "\n", -1);
	for (char **l = lines; *l; l++) {
		char *tab = strchr(*l, '\t');
		if (!tab || tab == *l)
			continue;
		double *score = g_new(double, 1);
		*score = g_ascii_strtod(tab + 1, NULL);
		g_hash_table_insert(pieces, g_strndup(*l, tab - *l), score);
	}
	return pieces;
}

// Appends the word's pieces (with a space before each) to out: the split with the highest sum of
// log probabilities, the first found of equal ones; FALSE if the pieces cannot make it
static gboolean split_word(GHashTable *pieces, const char *word, GString *out)
{
	g_autofree char *text = g_strconcat(WORD_START, word, NULL);
	gsize n = strlen(text);
	g_autofree double *best = g_new0(double, n + 1);
	g_autofree gsize *from = g_new0(gsize, n + 1);
	g_autofree gboolean *reached = g_new0(gboolean, n + 1);
	reached[0] = TRUE;
	for (gsize end = 1; end <= n; end++) {
		for (gsize start = end > LONGEST_PIECE ? end - LONGEST_PIECE : 0; start < end; start++) {
			if (!reached[start])
				continue;
			g_autofree char *piece = g_strndup(text + start, end - start);
			const double *score = g_hash_table_lookup(pieces, piece);
			if (score && (!reached[end] || best[start] + *score > best[end])) {
				best[end] = best[start] + *score;
				from[end] = start;
				reached[end] = TRUE;
			}
		}
	}
	if (!reached[n])
		return FALSE;
	g_autoptr(GArray) cuts = g_array_new(FALSE, FALSE, sizeof(gsize));
	for (gsize end = n; end > 0; end = from[end])
		g_array_prepend_val(cuts, end);
	gsize start = 0;
	for (guint i = 0; i < cuts->len; i++) {
		gsize end = g_array_index(cuts, gsize, i);
		g_string_append_c(out, ' ');
		g_string_append_len(out, text + start, end - start);
		start = end;
	}
	return TRUE;
}

// The keywords line for the words ("▁HE Y ... :1.5 #0.12 @HEY_THERE"), NULL if a word cannot be split
static char *keywords_line(const char *words, const char *pieces_file)
{
	g_autoptr(GHashTable) pieces = load_pieces(pieces_file);
	g_autoptr(GString) line = g_string_new(NULL);
	g_auto(GStrv) each = g_strsplit(words, " ", -1);
	if (!pieces)
		return NULL;
	for (char **w = each; *w; w++) {
		if (!split_word(pieces, *w, line)) {
			g_warning("\"%s\" cannot be made of the model's pieces", *w);
			return NULL;
		}
	}
	g_autofree char *label = g_strjoinv("_", each);
	g_string_append_printf(line, " " WORDS_TUNING " @%s\n", label);
	g_string_erase(line, 0, 1);
	return g_string_free(g_steal_pointer(&line), FALSE);
}

// --- the spotter -------------------------------------------------------------------------------

static gboolean load_spotter(void)
{
	SherpaOnnxKeywordSpotterConfig c;
	g_autofree char *phrase = g_settings_get_string(st.settings, KEY_PHRASE);
	g_autofree char *words = phrase_words(phrase);
	g_autofree char *line = NULL;
	if (words && strcmp(words, DEFAULT_WORDS) != 0) {
		line = keywords_line(words, MODEL_DIR "/pieces.txt");
		if (!line)
			g_warning("listening for \"Hey Plinius\" instead of \"%s\"", phrase);
	} else if (!words) {
		g_warning("no words in \"%s\": listening for \"Hey Plinius\"", phrase);
	}
	memset(&c, 0, sizeof c);
	c.feat_config.sample_rate = SAMPLE_RATE;
	c.feat_config.feature_dim = 80;
	c.model_config.transducer.encoder = MODEL_DIR "/encoder.int8.onnx";
	c.model_config.transducer.decoder = MODEL_DIR "/decoder.int8.onnx";
	c.model_config.transducer.joiner = MODEL_DIR "/joiner.int8.onnx";
	c.model_config.tokens = MODEL_DIR "/tokens.txt";
	c.model_config.num_threads = 1;
	c.model_config.provider = "cpu";
	c.max_active_paths = 4;
	c.num_trailing_blanks = 1;
	c.keywords_score = 1.0;
	c.keywords_threshold = 0.25;
	// sherpa-onnx refuses a keywords_buf next to a keywords_file: one of the two
	if (line) {
		c.keywords_buf = line;
		c.keywords_buf_size = strlen(line);
	} else {
		c.keywords_file = MODEL_DIR "/keywords.txt";
	}
	st.spotter = SherpaOnnxCreateKeywordSpotter(&c);
	if (!st.spotter) {
		g_warning("the keyword model in %s did not load: not listening", MODEL_DIR);
		st.broken = TRUE;
		return FALSE;
	}
	g_free(st.words);
	st.words = g_strdup(line ? words : DEFAULT_WORDS);
	g_message("the wake word: %s", st.words);
	return TRUE;
}

static void drop_spotter(void)
{
	if (st.spotter)
		SherpaOnnxDestroyKeywordSpotter(st.spotter);
	st.spotter = NULL;
	st.broken = FALSE;
}

// --- sleep inhibitor ---------------------------------------------------------------------------

static void inhibit(void)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GUnixFDList) fds = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_with_unix_fd_list_sync(
		st.system, "org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
		"Inhibit", g_variant_new("(ssss)", "sleep", "Wake word", "listens for the wake word", "block"),
		G_VARIANT_TYPE("(h)"), G_DBUS_CALL_FLAGS_NONE, -1, NULL, &fds, NULL, &error);
	if (!reply) {
		// Listens anyway while the screen is on; at the charger the phone may sleep then
		g_warning("sleep inhibitor: %s", error->message);
		return;
	}
	gint32 index;
	g_variant_get(reply, "(h)", &index);
	st.inhibitor = g_unix_fd_list_get(fds, index, NULL);
}

static void uninhibit(void)
{
	if (st.inhibitor >= 0)
		close(st.inhibitor);
	st.inhibitor = -1;
}

// --- listening ---------------------------------------------------------------------------------

static void read_more(void);

static void stop_listening(void)
{
	if (st.cancel)
		g_cancellable_cancel(st.cancel);
	g_clear_object(&st.cancel);
	if (st.recorder) {
		g_subprocess_send_signal(st.recorder, SIGTERM);
		g_clear_object(&st.recorder);
	}
	if (st.stream) {
		SherpaOnnxDestroyOnlineStream(st.stream);
		st.stream = NULL;
	}
	uninhibit();
}

static void on_pressed(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	if (!reply) {
		g_warning("starting the assistant: %s", error->message);
		st.assistant_idle = TRUE;
		update();
	}
}

static void on_screen_woken(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	if (!reply)
		g_warning("turning the screen on: %s", error->message);
}

static gboolean on_after_word(gpointer data)
{
	st.after_word = 0;
	update();
	return G_SOURCE_REMOVE;
}

static void heard(void)
{
	g_message("heard the wake word");
	stop_listening();
	if (!st.display_on)
		g_dbus_connection_call(st.session, SCREENSAVER_NAME, SCREENSAVER_PATH, SCREENSAVER_NAME, "SetActive",
				       g_variant_new("(b)", FALSE), NULL, G_DBUS_CALL_FLAGS_NONE, -1, NULL,
				       on_screen_woken, NULL);
	st.after_word = g_timeout_add(AFTER_WORD_MS, on_after_word, NULL);
	// Until it says otherwise: the assistant has the microphone from now on
	st.assistant_idle = FALSE;
	g_dbus_connection_call(st.session, ASSISTANT_NAME, ASSISTANT_PATH, ASSISTANT_NAME, "Press", NULL, NULL,
			       G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_pressed, NULL);
	update();
}

// TRUE when the word was heard in these samples
static gboolean spot(const float *samples, gsize n)
{
	gboolean found = FALSE;
	SherpaOnnxOnlineStreamAcceptWaveform(st.stream, SAMPLE_RATE, samples, n);
	while (!found && SherpaOnnxIsKeywordStreamReady(st.spotter, st.stream)) {
		SherpaOnnxDecodeKeywordStream(st.spotter, st.stream);
		const SherpaOnnxKeywordResult *r = SherpaOnnxGetKeywordResult(st.spotter, st.stream);
		found = r->keyword && r->keyword[0];
		SherpaOnnxDestroyKeywordResult(r);
	}
	if (found)
		SherpaOnnxResetKeywordStream(st.spotter, st.stream);
	return found;
}

static gboolean on_restart(gpointer data)
{
	st.restart = 0;
	update();
	return G_SOURCE_REMOVE;
}

static void on_read(GObject *source, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	gssize n = g_input_stream_read_finish(G_INPUT_STREAM(source), result, &error);
	if (n < 0 && g_error_matches(error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
		return;
	if (n <= 0) {
		// Microphone gone or PipeWire restarted
		g_warning("the microphone closed%s%s: listening again in %d s", error ? ": " : "",
			  error ? error->message : "", RESTART_S);
		stop_listening();
		st.restart = g_timeout_add_seconds(RESTART_S, on_restart, NULL);
		update();
		return;
	}
	st.have += n;
	gsize whole = st.have / sizeof(float) * sizeof(float);
	float samples[READ_BYTES / sizeof(float)];
	memcpy(samples, st.buf, whole);
	memmove(st.buf, st.buf + whole, st.have - whole);
	st.have -= whole;
	if (spot(samples, whole / sizeof(float)))
		heard();
	else
		read_more();
}

static void read_more(void)
{
	GInputStream *out = g_subprocess_get_stdout_pipe(st.recorder);
	g_input_stream_read_async(out, st.buf + st.have, sizeof st.buf - st.have, G_PRIORITY_DEFAULT, st.cancel,
				  on_read, NULL);
}

static void start_listening(void)
{
	g_autoptr(GError) error = NULL;
	if (!st.spotter && !load_spotter())
		return;
	// Raw 16 kHz mono float32 to stdout from the phone's microphone
	st.recorder = g_subprocess_new(G_SUBPROCESS_FLAGS_STDOUT_PIPE, &error, "pw-record", "--raw", "--rate", "16000",
				       "--channels", "1", "--format", "f32", "--latency", "100ms", "--target",
				       MICROPHONE, "-P", "{ application.name = \"Wake word\" node.description = \"Wake word\" }",
				       "-", NULL);
	if (!st.recorder) {
		g_warning("pw-record: %s: listening again in %d s", error->message, RESTART_S);
		st.restart = g_timeout_add_seconds(RESTART_S, on_restart, NULL);
		return;
	}
	st.stream = SherpaOnnxCreateKeywordStream(st.spotter);
	st.cancel = g_cancellable_new();
	st.have = 0;
	inhibit();
	read_more();
}

// Listens or not, as the state says now; logs each change
static void update(void)
{
	const char *why_not, *why = listen_reason(&why_not);
	if (why && !st.recorder && !st.restart)
		start_listening();
	else if (!why && st.recorder)
		stop_listening();
	const char *said = st.recorder ? why : why_not ? why_not : "waiting for the microphone";
	if (said != st.said)
		g_message(st.recorder ? "listening: %s" : "not listening: %s", said);
	st.said = said;
}

// --- what the phone does -----------------------------------------------------------------------

static void on_display(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
		       const char *signal, GVariant *params, gpointer data)
{
	const char *state;
	g_variant_get(params, "(&s)", &state);
	st.display_on = strcmp(state, "off") != 0;
	update();
}

static void on_display_reply(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	if (reply)
		on_display(NULL, NULL, NULL, NULL, NULL, reply, NULL);
	else
		g_warning("display state: %s", error->message);	// taken as on
}

static void power_from(GVariant *on_battery)
{
	st.charging = !g_variant_get_boolean(on_battery);
	update();
}

static void on_power_changed(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			     const char *signal, GVariant *params, gpointer data)
{
	g_autoptr(GVariant) changed = g_variant_get_child_value(params, 1);
	g_autoptr(GVariant) on_battery = g_variant_lookup_value(changed, "OnBattery", G_VARIANT_TYPE_BOOLEAN);
	if (on_battery)
		power_from(on_battery);
}

static void on_power_reply(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	g_autoptr(GVariant) boxed = reply ? g_variant_get_child_value(reply, 0) : NULL;
	g_autoptr(GVariant) value = boxed ? g_variant_get_variant(boxed) : NULL;
	if (value && g_variant_is_of_type(value, G_VARIANT_TYPE_BOOLEAN))
		power_from(value);
	else if (!reply)
		g_warning("charging state: %s", error->message);
}

// An object of the ObjectManager's reply has the interface iface (and match() says yes, if given)
static gboolean any_object(GVariant *reply, const char *iface, gboolean (*match)(GVariant *props))
{
	g_autoptr(GVariant) objects = g_variant_get_child_value(reply, 0);
	GVariantIter iter;
	GVariant *ifaces;
	gboolean found = FALSE;
	g_variant_iter_init(&iter, objects);
	while (!found && g_variant_iter_next(&iter, "{&o@a{sa{sv}}}", NULL, &ifaces)) {
		g_autoptr(GVariant) props = g_variant_lookup_value(ifaces, iface, G_VARIANT_TYPE_VARDICT);
		found = props && (!match || match(props));
		g_variant_unref(ifaces);
	}
	return found;
}

static gboolean is_car(GVariant *device)
{
	gboolean connected = FALSE;
	guint32 cod = 0;
	g_variant_lookup(device, "Connected", "b", &connected);
	g_variant_lookup(device, "Class", "u", &cod);
	return connected && (cod & COD_MASK) == COD_CAR_AUDIO;
}

static void on_devices(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	// No Bluetooth: no car
	st.car = reply && any_object(reply, BLUEZ_DEVICE, is_car);
	update();
}

static void ask_devices(void)
{
	g_dbus_connection_call(st.system, BLUEZ_NAME, "/", OBJECT_MANAGER, "GetManagedObjects", NULL,
			       G_VARIANT_TYPE("(a{oa{sa{sv}}})"), G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_devices, NULL);
}

static void on_bluez_changed(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			     const char *signal, GVariant *params, gpointer data)
{
	ask_devices();
}

static void on_calls(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	st.in_call = reply && any_object(reply, CALLS_CALL, NULL);
	update();
}

static void ask_calls(void)
{
	g_dbus_connection_call(st.session, CALLS_NAME, CALLS_PATH, OBJECT_MANAGER, "GetManagedObjects", NULL,
			       G_VARIANT_TYPE("(a{oa{sa{sv}}})"), G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_calls, NULL);
}

static void on_calls_changed(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			     const char *signal, GVariant *params, gpointer data)
{
	ask_calls();
}

static void on_calls_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer data)
{
	ask_calls();
}

static void on_calls_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	st.in_call = FALSE;
	update();
}

// --- the assistant -----------------------------------------------------------------------------

static void state_from(GVariant *state)
{
	st.assistant_idle = strcmp(g_variant_get_string(state, NULL), "idle") == 0;
	update();
}

static void on_assistant_changed(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
				 const char *signal, GVariant *params, gpointer data)
{
	g_autoptr(GVariant) changed = g_variant_get_child_value(params, 1);
	g_autoptr(GVariant) state = g_variant_lookup_value(changed, "State", G_VARIANT_TYPE_STRING);
	if (state)
		state_from(state);
}

static void on_state_reply(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	g_autoptr(GVariant) boxed = reply ? g_variant_get_child_value(reply, 0) : NULL;
	g_autoptr(GVariant) value = boxed ? g_variant_get_variant(boxed) : NULL;
	if (value && g_variant_is_of_type(value, G_VARIANT_TYPE_STRING))
		state_from(value);
	else if (!reply)
		g_warning("assistant state: %s", error->message);
}

static void on_assistant_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer data)
{
	st.assistant = TRUE;
	g_dbus_connection_call(st.session, ASSISTANT_NAME, ASSISTANT_PATH, PROPERTIES, "Get",
			       g_variant_new("(ss)", ASSISTANT_NAME, "State"), G_VARIANT_TYPE("(v)"),
			       G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_state_reply, NULL);
	update();
}

static void on_assistant_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	st.assistant = FALSE;
	st.assistant_idle = TRUE;
	update();
}

static void on_switch(GSettings *settings, const char *key, gpointer data)
{
	st.enabled = g_settings_get_boolean(settings, KEY);
	update();
}

// New words: the spotter is loaded anew with them (listening goes on at once if it may)
static void on_phrase(GSettings *settings, const char *key, gpointer data)
{
	stop_listening();
	drop_spotter();
	update();
}

static gboolean on_term(gpointer data)
{
	stop_listening();
	g_main_loop_quit(st.loop);
	return G_SOURCE_REMOVE;
}

int main(int argc, char **argv)
{
	g_autoptr(GError) error = NULL;
	GSettingsSchemaSource *source = g_settings_schema_source_get_default();
	g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup(source, SCHEMA, TRUE) : NULL;
	if (!schema) {
		g_printerr("no %s schema: glib-compile-schemas has not run\n", SCHEMA);
		return 1;
	}
	st.session = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, &error);
	st.system = st.session ? g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, &error) : NULL;
	if (!st.system) {
		g_printerr("D-Bus: %s\n", error->message);
		return 1;
	}
	st.loop = g_main_loop_new(NULL, FALSE);
	st.settings = g_settings_new(SCHEMA);
	st.enabled = g_settings_get_boolean(st.settings, KEY);
	g_signal_connect(st.settings, "changed::" KEY, G_CALLBACK(on_switch), NULL);
	g_signal_connect(st.settings, "changed::" KEY_PHRASE, G_CALLBACK(on_phrase), NULL);

	g_dbus_connection_signal_subscribe(st.system, MCE_NAME, "com.nokia.mce.signal", "display_status_ind",
					   "/com/nokia/mce/signal", NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_display, NULL,
					   NULL);
	g_dbus_connection_call(st.system, MCE_NAME, "/com/nokia/mce/request", "com.nokia.mce.request",
			       "get_display_status", NULL, G_VARIANT_TYPE("(s)"), G_DBUS_CALL_FLAGS_NONE, -1, NULL,
			       on_display_reply, NULL);
	g_dbus_connection_signal_subscribe(st.system, UPOWER_NAME, PROPERTIES, "PropertiesChanged", UPOWER_PATH,
					   UPOWER_NAME, G_DBUS_SIGNAL_FLAGS_NONE, on_power_changed, NULL, NULL);
	g_dbus_connection_call(st.system, UPOWER_NAME, UPOWER_PATH, PROPERTIES, "Get",
			       g_variant_new("(ss)", UPOWER_NAME, "OnBattery"), G_VARIANT_TYPE("(v)"),
			       G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_power_reply, NULL);
	g_dbus_connection_signal_subscribe(st.system, BLUEZ_NAME, PROPERTIES, "PropertiesChanged", NULL, BLUEZ_DEVICE,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_bluez_changed, NULL, NULL);
	g_dbus_connection_signal_subscribe(st.system, BLUEZ_NAME, OBJECT_MANAGER, "InterfacesRemoved", NULL, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_bluez_changed, NULL, NULL);
	ask_devices();

	g_dbus_connection_signal_subscribe(st.session, CALLS_NAME, OBJECT_MANAGER, "InterfacesAdded", CALLS_PATH,
					   NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_calls_changed, NULL, NULL);
	g_dbus_connection_signal_subscribe(st.session, CALLS_NAME, OBJECT_MANAGER, "InterfacesRemoved", CALLS_PATH,
					   NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_calls_changed, NULL, NULL);
	g_bus_watch_name_on_connection(st.session, CALLS_NAME, G_BUS_NAME_WATCHER_FLAGS_NONE, on_calls_appeared,
				       on_calls_vanished, NULL, NULL);
	g_dbus_connection_signal_subscribe(st.session, ASSISTANT_NAME, PROPERTIES, "PropertiesChanged",
					   ASSISTANT_PATH, ASSISTANT_NAME, G_DBUS_SIGNAL_FLAGS_NONE,
					   on_assistant_changed, NULL, NULL);
	g_bus_watch_name_on_connection(st.session, ASSISTANT_NAME, G_BUS_NAME_WATCHER_FLAGS_NONE,
				       on_assistant_appeared, on_assistant_vanished, NULL, NULL);

	g_unix_signal_add(SIGTERM, on_term, NULL);
	g_unix_signal_add(SIGINT, on_term, NULL);
	update();
	g_main_loop_run(st.loop);
	return 0;
}
