// plinius-wakeword: "Hey Plinius" starts the voice assistant, as its button does.
//
// The words are set in GNOME Settings > AI > Wake Word (org.plinius.wakeword phrase), "Hey
// Plinius" by default. Off unless switched on there (org.plinius.wakeword enabled). Even then the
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
// Recognition in two steps, on 16 kHz mono float samples from pw-record on the phone's microphone:
//
//   1. Silero VAD (plinius-dictate-models, under 1 % of a core) cuts the speech into utterances.
//      Only short ones (SHORTEST_S to LONGEST_S) can be the word: a pause before and after it.
//   2. NeMo Canary 180M (plinius-dictate-canary) writes such an utterance down, in the assistant's
//      language (org.plinius.ai language; "auto": the system language). The text is the word when
//      it sounds like the phrase: the same Cologne phonetics code and at least MIN_SIMILAR of the
//      letters alike, from its first or second word on ("E Plenius" is "Hey Plinius").
//
// The small English keyword spotter that came before heard a German "Hey Plini" in 0 of 9 tries
// on the phone (2026-12-08); Canary wrote 9 of 9 down as "Hey Plini" and none of 18 commands as
// such. Canary costs about 450 MB while loaded and 0.25 s per short utterance: it is loaded at the
// first listening (about 1 s) and dropped KEEP_MODEL_S after listening stopped (the screen off,
// the assistant at work). Nothing is recorded or kept: the samples and the texts are gone once
// compared, and no text is logged.
//
// After the word the microphone closes, the assistant gets Press() and has it to itself; listening
// starts again once the assistant is idle (at the earliest AFTER_WORD_MS later). With the screen
// off (charging, in the car) the word turns it on first (Phosh's org.gnome.ScreenSaver SetActive
// false; the phone stays locked), so that the light at the notch shows that the assistant listens,
// as after the button.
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
#define AI_SCHEMA "org.plinius.ai"
#define KEY_LANGUAGE "language"

#define DEFAULT_PHRASE "Hey Plinius"
#define MODEL_DIR "/usr/share/plinius-dictate"
#define VAD_MODEL MODEL_DIR "/silero_vad_v5.onnx"
#define CANARY_DIR MODEL_DIR "/canary-180m-flash-int8"
#define SAMPLE_RATE 16000
// Samples per VAD step, as Silero is trained for 16 kHz
#define VAD_WINDOW 512
// Utterances that can be the word, in seconds: "Hey Plini" took 0.8 to 1.0 s on the phone
#define SHORTEST_S 0.3
#define LONGEST_S 3.0
// How alike the letters of what was heard and of the phrase are at least (1 - edits / length)
#define MIN_SIMILAR 0.6
// Canary is kept this long after listening stopped
#define KEEP_MODEL_S 60
// The phone's microphone: the source audio-hal-bridge makes of the HAL's input. Never a
// headset's: that would switch it from music to hands-free for as long as the word is listened for,
// and a headset in hands-free sends no play/pause to the players. node.dont-reconnect keeps the
// stream there: WirePlumber lets a stream linked to the default source follow the default from
// then on, and a headset that connects makes its microphone the default (new-device-default.lua).
// Should the microphone go away, pw-record ends and is started again on it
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
	GSettings *ai;		// org.plinius.ai, NULL without plinius-ai
	GDBusConnection *session, *system;
	gboolean enabled;	// the switch in Settings
	gboolean assistant;	// the assistant is on the bus
	gboolean assistant_idle;
	gboolean in_call;
	gboolean display_on;
	gboolean charging;
	gboolean car;
	gboolean broken;	// a model did not load: nothing to listen with
	char *words;		// the phrase as words ("HEY PLINIUS")
	char *language;		// what Canary is told to hear
	guint after_word;	// AFTER_WORD_MS after the word
	guint restart;		// RESTART_S after pw-record ended by itself
	guint keep;		// KEEP_MODEL_S after listening stopped
	const SherpaOnnxVoiceActivityDetector *vad;
	const SherpaOnnxOfflineRecognizer *canary;
	GSubprocess *recorder;	// pw-record, while listening
	GCancellable *cancel;
	char buf[READ_BYTES];
	gsize have;		// bytes in buf not yet fed (part of a sample)
	float window[VAD_WINDOW];
	int filled;		// samples in window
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

// Words of a phrase or of what was heard: upper case letters, umlauts as AE, OE, UE, ß as SS,
// other letters without their accents; spaces, hyphens, digits and signs part the words. NULL if
// no letter is left. Settings (cc-ai-panel.c) takes a phrase by the same rules.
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

// Cologne phonetics of upper case letters (anything else is skipped): one digit per sound, the
// same digit not twice in a row, no 0 (vowels) but at the start. "HEYPLINI" and "EPLINY": "0156"
static char *cologne(const char *letters)
{
	g_autoptr(GString) letters_only = g_string_new(NULL);
	for (const char *p = letters; *p; p++)
		if (*p >= 'A' && *p <= 'Z')
			g_string_append_c(letters_only, *p);
	const char *s = letters_only->str;
	gsize n = letters_only->len;
	GString *raw = g_string_new(NULL);
	for (gsize i = 0; i < n; i++) {
		char c = s[i], prev = i ? s[i - 1] : 0, next = i + 1 < n ? s[i + 1] : 0;
		const char *code;
		switch (c) {
		case 'A': case 'E': case 'I': case 'J': case 'O': case 'U': case 'Y': code = "0"; break;
		case 'H': code = ""; break;
		case 'B': code = "1"; break;
		case 'P': code = next == 'H' ? "3" : "1"; break;
		case 'D': case 'T': code = next && strchr("CSZ", next) ? "8" : "2"; break;
		case 'F': case 'V': case 'W': code = "3"; break;
		case 'G': case 'K': case 'Q': code = "4"; break;
		case 'C':
			if (i == 0)
				code = next && strchr("AHKLOQRUX", next) ? "4" : "8";
			else
				code = next && strchr("AHKOQUX", next) && !strchr("SZ", prev) ? "4" : "8";
			break;
		case 'X': code = prev && strchr("CKQ", prev) ? "8" : "48"; break;
		case 'L': code = "5"; break;
		case 'M': case 'N': code = "6"; break;
		case 'R': code = "7"; break;
		default: code = "8"; break;	// S, Z
		}
		g_string_append(raw, code);
	}
	GString *out = g_string_new(NULL);
	for (gsize i = 0; i < raw->len; i++) {
		char d = raw->str[i];
		if (i > 0 && d == raw->str[i - 1])
			continue;
		if (d == '0' && i > 0)
			continue;
		g_string_append_c(out, d);
	}
	g_string_free(raw, TRUE);
	return g_string_free(out, FALSE);
}

// 1 - the edits from a to b per letter of the longer one
static double similarity(const char *a, const char *b)
{
	gsize la = strlen(a), lb = strlen(b);
	if (!la || !lb)
		return la == lb;
	g_autofree gsize *row = g_new(gsize, lb + 1);
	for (gsize j = 0; j <= lb; j++)
		row[j] = j;
	for (gsize i = 1; i <= la; i++) {
		gsize diagonal = row[0];
		row[0] = i;
		for (gsize j = 1; j <= lb; j++) {
			gsize above = row[j];
			gsize best = diagonal + (a[i - 1] != b[j - 1]);
			best = MIN(best, above + 1);
			best = MIN(best, row[j - 1] + 1);
			row[j] = best;
			diagonal = above;
		}
	}
	return 1.0 - (double)row[lb] / MAX(la, lb);
}

// Whether the text sounds like the words: some run of its words, from its first or second one
// on, has the words' Cologne code and letters at least MIN_SIMILAR alike
static gboolean sounds_like(const char *text, const char *words)
{
	g_autofree char *heard = phrase_words(text);
	if (!heard)
		return FALSE;
	g_auto(GStrv) want = g_strsplit(words, " ", -1);
	g_autofree char *want_letters = g_strjoinv("", want);
	g_autofree char *want_code = cologne(want_letters);
	g_auto(GStrv) each = g_strsplit(heard, " ", -1);
	guint n = g_strv_length(each), most = g_strv_length(want) + 1;
	for (guint from = 0; from < MIN(n, 2); from++) {
		g_autoptr(GString) run = g_string_new(NULL);
		for (guint to = from; to < n && to - from < most; to++) {
			g_string_append(run, each[to]);
			g_autofree char *code = cologne(run->str);
			if (strcmp(code, want_code) == 0 && similarity(run->str, want_letters) >= MIN_SIMILAR)
				return TRUE;
		}
	}
	return FALSE;
}

// The words to listen for: the phrase's, or "Hey Plinius" if it has none
static void take_phrase(void)
{
	g_autofree char *phrase = g_settings_get_string(st.settings, KEY_PHRASE);
	g_free(st.words);
	st.words = phrase_words(phrase);
	if (!st.words) {
		g_warning("no words in \"%s\": listening for \"" DEFAULT_PHRASE "\"", phrase);
		st.words = phrase_words(DEFAULT_PHRASE);
	}
}

// --- the models --------------------------------------------------------------------------------

// The language Canary hears: the assistant's, else the system's; English if Canary knows neither
static char *wake_language(void)
{
	g_autofree char *set = st.ai ? g_settings_get_string(st.ai, KEY_LANGUAGE) : NULL;
	char language[3] = "en";
	if (set && strcmp(set, "auto") != 0) {
		g_strlcpy(language, set, sizeof language);
	} else {
		const char *const *names = g_get_language_names();
		if (names[0] && g_ascii_isalpha(names[0][0]) && g_ascii_isalpha(names[0][1]))
			g_strlcpy(language, names[0], sizeof language);
	}
	language[0] = g_ascii_tolower(language[0]);
	language[1] = g_ascii_tolower(language[1]);
	for (const char *const *known = (const char *const[]){ "de", "en", "es", "fr", NULL }; *known; known++)
		if (strcmp(language, *known) == 0)
			return g_strdup(language);
	return g_strdup("en");
}

static const SherpaOnnxVoiceActivityDetector *create_vad(void)
{
	SherpaOnnxVadModelConfig c;
	memset(&c, 0, sizeof c);
	c.silero_vad.model = VAD_MODEL;
	c.silero_vad.threshold = 0.5f;
	// A shorter pause than dictation's 0.5 s ends the word: the assistant comes sooner
	c.silero_vad.min_silence_duration = 0.4f;
	c.silero_vad.min_speech_duration = 0.1f;
	c.silero_vad.window_size = VAD_WINDOW;
	// Longer speech is no wake word; cut early, it is skipped anyway
	c.silero_vad.max_speech_duration = 5.0f;
	c.sample_rate = SAMPLE_RATE;
	c.num_threads = 1;
	c.provider = "cpu";
	return SherpaOnnxCreateVoiceActivityDetector(&c, 10.0f);
}

static const SherpaOnnxOfflineRecognizer *load_canary(const char *language)
{
	SherpaOnnxOfflineRecognizerConfig c;
	memset(&c, 0, sizeof c);
	c.feat_config.sample_rate = SAMPLE_RATE;
	c.feat_config.feature_dim = 80;
	c.model_config.canary.encoder = CANARY_DIR "/encoder.int8.onnx";
	c.model_config.canary.decoder = CANARY_DIR "/decoder.int8.onnx";
	c.model_config.canary.src_lang = language;
	c.model_config.canary.tgt_lang = language;
	c.model_config.canary.use_pnc = 0;
	c.model_config.tokens = CANARY_DIR "/tokens.txt";
	// 2 threads: 0.25 s per short utterance on the phone, the other cores stay free
	c.model_config.num_threads = 2;
	c.model_config.provider = "cpu";
	c.decoding_method = "greedy_search";
	return SherpaOnnxCreateOfflineRecognizer(&c);
}

static gboolean load_models(void)
{
	if (!st.vad && !(st.vad = create_vad())) {
		g_warning("the voice activity model %s did not load: not listening", VAD_MODEL);
		st.broken = TRUE;
		return FALSE;
	}
	if (!st.canary) {
		gint64 start = g_get_monotonic_time();
		g_free(st.language);
		st.language = wake_language();
		st.canary = load_canary(st.language);
		if (!st.canary) {
			g_warning("the speech model in %s did not load: not listening", CANARY_DIR);
			st.broken = TRUE;
			return FALSE;
		}
		g_message("Canary (%s) loaded in %.1f s", st.language, (g_get_monotonic_time() - start) / 1e6);
		g_message("the wake word: %s", st.words);
	}
	return TRUE;
}

// Canary freed (it is the large one); the next listening loads it again
static void drop_models(void)
{
	g_clear_handle_id(&st.keep, g_source_remove);
	if (st.canary) {
		SherpaOnnxDestroyOfflineRecognizer(st.canary);
		g_message("Canary dropped");
	}
	st.canary = NULL;
	st.broken = FALSE;
}

static gboolean on_keep_over(gpointer data)
{
	st.keep = 0;
	drop_models();
	return G_SOURCE_REMOVE;
}

// What Canary writes for the samples; NULL if nothing
static char *recognize(const float *samples, int32_t n)
{
	const SherpaOnnxOfflineStream *stream = SherpaOnnxCreateOfflineStream(st.canary);
	SherpaOnnxAcceptWaveformOffline(stream, SAMPLE_RATE, samples, n);
	SherpaOnnxDecodeOfflineStream(st.canary, stream);
	const SherpaOnnxOfflineRecognizerResult *r = SherpaOnnxGetOfflineStreamResult(stream);
	char *text = r && r->text ? g_strdup(r->text) : NULL;
	if (r)
		SherpaOnnxDestroyOfflineRecognizerResult(r);
	SherpaOnnxDestroyOfflineStream(stream);
	return text;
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
		// Speech cut off is forgotten; Canary stays a while for the next listening
		SherpaOnnxVoiceActivityDetectorReset(st.vad);
		if (st.canary && !st.keep)
			st.keep = g_timeout_add_seconds(KEEP_MODEL_S, on_keep_over, NULL);
	}
	st.filled = 0;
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

// Whether an utterance the VAD cut is the word
static gboolean is_the_word(const SherpaOnnxSpeechSegment *segment)
{
	double seconds = (double)segment->n / SAMPLE_RATE;
	if (seconds < SHORTEST_S || seconds > LONGEST_S)
		return FALSE;
	g_autofree char *text = recognize(segment->samples, segment->n);
	return text && sounds_like(text, st.words);
}

// TRUE when the word was heard in these samples
static gboolean spot(const float *samples, gsize n)
{
	gboolean found = FALSE;
	for (gsize i = 0; i < n; i++) {
		st.window[st.filled++] = samples[i];
		if (st.filled < VAD_WINDOW)
			continue;
		SherpaOnnxVoiceActivityDetectorAcceptWaveform(st.vad, st.window, VAD_WINDOW);
		st.filled = 0;
	}
	while (!found && !SherpaOnnxVoiceActivityDetectorEmpty(st.vad)) {
		const SherpaOnnxSpeechSegment *segment = SherpaOnnxVoiceActivityDetectorFront(st.vad);
		found = is_the_word(segment);
		SherpaOnnxDestroySpeechSegment(segment);
		SherpaOnnxVoiceActivityDetectorPop(st.vad);
	}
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
	if (!load_models())
		return;
	g_clear_handle_id(&st.keep, g_source_remove);
	// Raw 16 kHz mono float32 to stdout from the phone's microphone
	st.recorder = g_subprocess_new(G_SUBPROCESS_FLAGS_STDOUT_PIPE, &error, "pw-record", "--raw", "--rate", "16000",
				       "--channels", "1", "--format", "f32", "--latency", "100ms", "--target",
				       MICROPHONE, "-P",
				       "{ application.name = \"Wake word\" node.description = \"Wake word\" "
				       "node.dont-reconnect = true }",
				       "-", NULL);
	if (!st.recorder) {
		g_warning("pw-record: %s: listening again in %d s", error->message, RESTART_S);
		st.restart = g_timeout_add_seconds(RESTART_S, on_restart, NULL);
		return;
	}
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

// New words: compared from the next utterance on; a model that did not load is tried again
static void on_phrase(GSettings *settings, const char *key, gpointer data)
{
	take_phrase();
	if (st.broken) {
		st.broken = FALSE;
		update();
	} else if (st.recorder) {
		g_message("the wake word: %s", st.words);
	}
}

// Another language: Canary is loaded anew for it (listening goes on at once if it may)
static void on_language(GSettings *settings, const char *key, gpointer data)
{
	stop_listening();
	drop_models();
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
	g_autoptr(GSettingsSchema) ai = source ? g_settings_schema_source_lookup(source, AI_SCHEMA, TRUE) : NULL;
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
	take_phrase();
	g_signal_connect(st.settings, "changed::" KEY, G_CALLBACK(on_switch), NULL);
	g_signal_connect(st.settings, "changed::" KEY_PHRASE, G_CALLBACK(on_phrase), NULL);
	if (ai && g_settings_schema_has_key(ai, KEY_LANGUAGE)) {
		st.ai = g_settings_new(AI_SCHEMA);
		g_signal_connect(st.ai, "changed::" KEY_LANGUAGE, G_CALLBACK(on_language), NULL);
	}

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
