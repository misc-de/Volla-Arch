/* PipeWire's ModemManager proxy of the hands-free gateway (spa/plugins/bluez5/modemmanager.c,
 * with our patches) on the test's own session bus: which modem it takes and what it tells the
 * headset about the network.
 *
 * Usage: hfp_modem_harness MILLISECONDS
 * Prints one line per event: "modem PATH" (or "modem -"), first and after each D-Bus message
 * that changed the modem taken, "service 0|1" and "signal N" as the gateway would put them into
 * +CIND (while the message is handled, so before its "modem" line), and at the end
 * "available 0|1" (mm_is_available). */

#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include <spa/support/log-impl.h>

#include "modemmanager.c"

/* Quiet once the run is over: mm_unregister() clears the service as the gateway goes away */
static bool quiet;

static void on_service(bool available, void *user_data)
{
	if (quiet)
		return;
	printf("service %d\n", available);
	fflush(stdout);
}

static void on_signal(unsigned int strength, void *user_data)
{
	if (quiet)
		return;
	printf("signal %u\n", strength);
	fflush(stdout);
}

static const struct mm_ops ops = {
	.set_modem_service = on_service,
	.set_modem_signal_strength = on_signal,
};

static long now_ms(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void report_modem(struct impl *this, char **last)
{
	const char *path = this->modem.path ? this->modem.path : "-";

	if (*last && spa_streq(*last, path))
		return;
	free(*last);
	*last = strdup(path);
	printf("modem %s\n", path);
	fflush(stdout);
}

int main(int argc, char *argv[])
{
	SPA_LOG_IMPL(logger);
	static const struct spa_dict_item items[] = {
		{ "bluez5.hfphsp-backend-native-modem", "any" },
	};
	const struct spa_dict info = SPA_DICT_INIT_ARRAY(items);
	DBusError err;
	DBusConnection *conn;
	struct impl *this;
	char *last = NULL;
	long end;

	if (argc != 2)
		return 2;
	end = now_ms() + atol(argv[1]);

	dbus_error_init(&err);
	conn = dbus_bus_get_private(DBUS_BUS_SESSION, &err);
	if (conn == NULL) {
		fprintf(stderr, "no session bus: %s\n", err.message);
		return 1;
	}
	dbus_connection_set_exit_on_disconnect(conn, false);

	this = mm_register(&logger.log, conn, &info, &ops, NULL);
	if (this == NULL)
		return 1;
	while (now_ms() < end) {
		dbus_connection_read_write_dispatch(conn, 20);
		report_modem(this, &last);
	}
	printf("available %d\n", mm_is_available(this));
	fflush(stdout);

	quiet = true;
	mm_unregister(this);
	free(last);
	dbus_connection_close(conn);
	dbus_connection_unref(conn);
	return 0;
}
