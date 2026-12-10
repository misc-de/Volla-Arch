/* The hands-free gateway's AT command parser (rfcomm_hfp_ag in spa/plugins/bluez5/backend-native.c,
 * with our patches) as a headset meets it, without Bluetooth: the replies it writes to the RFCOMM
 * socket, and the VoiceRecognition signal it sends the voice assistant on the session bus
 * (DBUS_SESSION_BUS_ADDRESS). The rest of the plugin (devices, transports, the ModemManager
 * proxy, the telephony service) is stubbed.
 *
 * Usage: hfp_bvra_harness MODEM NETWORK COMMAND...
 * MODEM 0|1: whether a modem is there (mm_is_available), NETWORK 0|1: whether it has service.
 * Prints "COMMAND -> REPLY[|REPLY...]" per command, "unhandled" when the parser leaves it to its
 * caller (which answers ERROR). */

#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>

#include <spa/support/log-impl.h>

#include "backend-native.c"

/* ----- the ModemManager proxy: a modem or none, nothing to do with calls ----- */

static bool modem_present;

void *mm_register(struct spa_log *log, void *dbus_connection, const struct spa_dict *info,
		  const struct mm_ops *ops, void *user_data) { return NULL; }
void mm_unregister(void *data) {}
bool mm_is_available(void *modemmanager) { return modem_present; }
unsigned int mm_supported_features(void) { return 0; }
bool mm_answer_call(void *modemmanager, void *user_data, enum cmee_error *error)
{ *error = CMEE_AG_FAILURE; return false; }
bool mm_hangup_call(void *modemmanager, void *user_data, enum cmee_error *error)
{ *error = CMEE_AG_FAILURE; return false; }
bool mm_do_call(void *modemmanager, const char *number, void *user_data, enum cmee_error *error)
{ *error = CMEE_AG_FAILURE; return false; }
bool mm_send_dtmf(void *modemmanager, const char *dtmf, void *user_data, enum cmee_error *error)
{ *error = CMEE_AG_FAILURE; return false; }
const char *mm_get_incoming_call_number(void *modemmanager) { return NULL; }
static struct spa_list no_calls = SPA_LIST_INIT(&no_calls);
struct spa_list *mm_get_calls(void *modemmanager) { return &no_calls; }

/* ----- the rest of the plugin ----- */

int spa_bt_adapter_has_msbc(struct spa_bt_adapter *adapter) { return 0; }
int spa_bt_device_add_profile(struct spa_bt_device *device, enum spa_bt_profile profile) { return 0; }
int spa_bt_device_check_profiles(struct spa_bt_device *device, bool force) { return 0; }
int spa_bt_device_connect_profile(struct spa_bt_device *device, enum spa_bt_profile profile) { return 0; }
struct spa_bt_device *spa_bt_device_find(struct spa_bt_monitor *monitor, const char *path) { return NULL; }
int spa_bt_device_report_battery_level(struct spa_bt_device *device, uint8_t percentage) { return 0; }
const struct media_codec *spa_bt_get_hfp_codec(struct spa_bt_monitor *monitor, unsigned int hfp_codec_id)
{ return NULL; }
static const struct media_codec * const no_codecs[] = { NULL };
const struct media_codec * const * spa_bt_get_media_codecs(struct spa_bt_monitor *monitor) { return no_codecs; }
int spa_bt_profiles_from_json_array(const char *str) { return 0; }
int spa_bt_quirks_get_features(const struct spa_bt_quirks *quirks, const struct spa_bt_adapter *adapter,
			       const struct spa_bt_device *device, uint32_t *features)
{ *features = 0; return 0; }
void spa_bt_sco_io_destroy(struct spa_bt_sco_io *io) {}
struct spa_bt_transport *spa_bt_transport_create(struct spa_bt_monitor *monitor, char *path, size_t extra)
{ return NULL; }
void spa_bt_transport_free(struct spa_bt_transport *transport) {}
void spa_bt_transport_set_state(struct spa_bt_transport *transport, enum spa_bt_transport_state state) {}
void telephony_ag_destroy(struct spa_bt_telephony_ag *ag) {}
struct spa_bt_telephony_ag *telephony_ag_new(struct spa_bt_telephony *telephony, size_t user_data_size)
{ return NULL; }
void telephony_ag_notify_updated_props(struct spa_bt_telephony_ag *ag) {}
int telephony_ag_register(struct spa_bt_telephony_ag *ag) { return 0; }
void telephony_ag_set_callbacks(struct spa_bt_telephony_ag *ag, const struct spa_bt_telephony_ag_callbacks *cbs,
				void *data) {}
void telephony_ag_transport_notify_updated_props(struct spa_bt_telephony_ag *ag) {}
void telephony_call_destroy(struct spa_bt_telephony_call *call) {}
void *telephony_call_get_user_data(struct spa_bt_telephony_call *call) { return NULL; }
struct spa_bt_telephony_call *telephony_call_new(struct spa_bt_telephony_ag *ag, size_t user_data_size)
{ return NULL; }
void telephony_call_notify_updated_props(struct spa_bt_telephony_call *call) {}
int telephony_call_register(struct spa_bt_telephony_call *call) { return 0; }
void telephony_call_set_callbacks(struct spa_bt_telephony_call *call,
				  const struct spa_bt_telephony_call_callbacks *cbs, void *data) {}
void telephony_free(struct spa_bt_telephony *telephony) {}
struct spa_bt_telephony *telephony_new(struct spa_log *log, struct spa_dbus *dbus, const struct spa_dict *info)
{ return NULL; }
void telephony_send_dbus_method_reply(struct spa_bt_telephony *telephony, DBusMessage *m,
				      enum spa_bt_telephony_error err, uint8_t cme_error) {}
void *upower_register(struct spa_log *log, void *dbus_connection,
		      void (*set_battery_level)(unsigned int level, void *user_data), void *user_data)
{ return NULL; }
void upower_unregister(void *data) {}

/* ----- spa_dbus: the session bus of the test ----- */

static DBusConnection *session;

static void *session_get(struct spa_dbus_connection *conn) { return session; }
static void session_destroy(struct spa_dbus_connection *conn) {}
static struct spa_dbus_connection session_wrapper = {
	.version = SPA_VERSION_DBUS_CONNECTION,
	.get = session_get,
	.destroy = session_destroy,
};

static struct spa_dbus_connection *get_connection(void *object, enum spa_dbus_type type)
{
	return type == SPA_DBUS_TYPE_SESSION && session ? &session_wrapper : NULL;
}

static const struct spa_dbus_methods dbus_methods = {
	.version = SPA_VERSION_DBUS_METHODS,
	.get_connection = get_connection,
};

/* What the gateway wrote to the headset since the last call, as "A|B" without CR LF */
static void print_replies(int fd, const char *command, bool handled)
{
	char buf[1024], out[1024] = "";
	ssize_t len;
	char *line, *save = NULL;

	len = recv(fd, buf, sizeof(buf) - 1, MSG_DONTWAIT);
	buf[len > 0 ? len : 0] = '\0';
	for (line = strtok_r(buf, "\r\n", &save); line; line = strtok_r(NULL, "\r\n", &save)) {
		if (out[0])
			strncat(out, "|", sizeof(out) - strlen(out) - 1);
		strncat(out, line, sizeof(out) - strlen(out) - 1);
	}
	printf("%s -> %s\n", command, handled ? out : "unhandled");
	fflush(stdout);
}

int main(int argc, char *argv[])
{
	SPA_LOG_IMPL(logger);
	struct spa_dbus dbus = { SPA_INTERFACE_INIT(SPA_TYPE_INTERFACE_DBus, SPA_VERSION_DBUS,
						    &dbus_methods, NULL) };
	static struct spa_bt_device device = { .address = "00:11:22:33:44:55" };
	struct impl backend = { 0 };
	struct rfcomm rfcomm = { 0 };
	DBusError err;
	int sv[2];

	if (argc < 3)
		return 2;
	modem_present = atoi(argv[1]);

	dbus_error_init(&err);
	if (getenv("DBUS_SESSION_BUS_ADDRESS")) {
		session = dbus_bus_get_private(DBUS_BUS_SESSION, &err);
		if (session == NULL) {
			fprintf(stderr, "no session bus: %s\n", err.message);
			return 1;
		}
		dbus_connection_set_exit_on_disconnect(session, false);
	}
	if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) < 0)
		return 1;

	backend.log = &logger.log;
	backend.dbus = &dbus;
	backend.modem.network_has_service = atoi(argv[2]);
	rfcomm.backend = &backend;
	rfcomm.device = &device;
	rfcomm.source.fd = sv[0];
	rfcomm.slc_configured = true;	/* AT+BRSF, CIND, CMER done */
	spa_list_init(&rfcomm.available_codec_list);
	spa_list_init(&rfcomm.cmd_send_queue);

	for (int i = 3; i < argc; i++) {
		char command[RFCOMM_MESSAGE_MAX_LENGTH + 1];
		bool handled;

		snprintf(command, sizeof(command), "%s", argv[i]);
		handled = rfcomm_hfp_ag(&rfcomm, command);
		print_replies(sv[1], argv[i], handled);
	}

	if (session) {
		dbus_connection_flush(session);
		dbus_connection_close(session);
		dbus_connection_unref(session);
	}
	close(sv[0]);
	close(sv[1]);
	return 0;
}
