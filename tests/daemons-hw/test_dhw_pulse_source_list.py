# pipewire-pulse-plinius 0001: the Pulse source list holds only microphones.
#
# Firefox's microphone choice showed "Monitor of ..." for every sink (Speaker, Earpiece and the
# role sinks Multimedia, Phone Calls, Ringtones, ...) and audio-hal-bridge's FM tuner source
# (plinius.hidden = true), which it even picked first. The patch leaves both out of the source
# list and its subscription events; named, they are still there (Emilia records the tuner with
# device=hal_fm_input, Settings' level meter opens a sink's monitor by its index).
#
# manager.c of the prepared tree (from the source cache) is compiled for the host as it is;
# send_object_event, do_get_info_list and the list's helpers are taken from its pulse-server.c
# and compiled with stand-ins for the message and client plumbing: a stand-in fill function
# prints each object the list asks for, the subscription queue prints each event.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PULSE = PKG / "pipewire-pulse-plinius"
PATCH = next(PULSE.glob("0001-pulse-server-no-monitors-and-hidden-sources-*.patch"))

HARNESS = r"""
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pipewire/pipewire.h>
#include "manager.h"
#include "defs.h"
#include "commands.h"
#include "log.h"

PW_LOG_TOPIC(mod_topic, "test.pulse");

/* Stand-ins for the client, its replies and the server's tables */
struct message { int unused; };
struct module { int unused; };
struct impl { struct pw_map modules; };
struct client { struct impl *impl; struct pw_manager *manager; const char *name; };

const struct command commands[COMMAND_MAX] = {
	[COMMAND_GET_SOURCE_INFO_LIST] = { "GET_SOURCE_INFO_LIST" },
	[COMMAND_GET_SINK_INFO_LIST] = { "GET_SINK_INFO_LIST" },
	[COMMAND_GET_CLIENT_INFO_LIST] = { "GET_CLIENT_INFO_LIST" },
	[COMMAND_GET_MODULE_INFO_LIST] = { "GET_MODULE_INFO_LIST" },
	[COMMAND_GET_CARD_INFO_LIST] = { "GET_CARD_INFO_LIST" },
	[COMMAND_GET_SINK_INPUT_INFO_LIST] = { "GET_SINK_INPUT_INFO_LIST" },
	[COMMAND_GET_SOURCE_OUTPUT_INFO_LIST] = { "GET_SOURCE_OUTPUT_INFO_LIST" },
	[COMMAND_GET_SOURCE_INFO] = { "GET_SOURCE_INFO" },
};

static struct message the_reply;
static struct message *reply_new(struct client *client, uint32_t tag)
{
	(void) client; (void) tag;
	return &the_reply;
}
static int client_queue_message(struct client *client, struct message *m)
{
	(void) client; (void) m;
	printf("reply\n");
	return 0;
}
static void client_queue_subscribe_event(struct client *client, uint32_t facility, uint32_t type,
		uint32_t index)
{
	(void) client;
	printf("event %s %s %u\n", facility == SUBSCRIPTION_EVENT_SINK ? "sink" :
	       facility == SUBSCRIPTION_EVENT_SOURCE ? "source" : "other",
	       type == SUBSCRIPTION_EVENT_NEW ? "new" : "remove", index);
}

static const char *node_name(struct pw_manager_object *o)
{
	return pw_properties_get(o->props, PW_KEY_NODE_NAME);
}

/* What pipewire-pulse lists as a source: a source by its name, a sink's monitor as name.monitor */
static int fill_source_info(struct client *client, struct message *m, struct pw_manager_object *o)
{
	(void) client; (void) m;
	if (pw_manager_object_is_monitor(o))
		printf("source %s.monitor\n", node_name(o));
	else if (pw_manager_object_is_source(o))
		printf("source %s\n", node_name(o));
	else
		return -ENOENT;
	return 0;
}
static int fill_sink_info(struct client *client, struct message *m, struct pw_manager_object *o)
{
	(void) client; (void) m;
	if (!pw_manager_object_is_sink(o))
		return -ENOENT;
	printf("sink %s\n", node_name(o));
	return 0;
}
#define NOTHING(name) \
static int name(struct client *client, struct message *m, struct pw_manager_object *o) \
{ (void) client; (void) m; (void) o; return -ENOENT; }
NOTHING(fill_client_info)
NOTHING(fill_module_info)
NOTHING(fill_card_info)
NOTHING(fill_sink_input_info)
NOTHING(fill_source_output_info)
static int fill_ext_module_info(struct client *client, struct message *m, struct module *module)
{
	(void) client; (void) m; (void) module;
	return 0;
}

@CODE@

/* Objects: "<media.class> <node.name> [<plinius.hidden>|-] [noinfo]"; then "list", "sinks",
 * "events" or "remove" */
#define MAX 16
static struct pw_manager_object objects[MAX];
static struct pw_node_info infos[MAX];
static int n_objects;

static void add_object(struct pw_manager *manager, const char *spec)
{
	char cls[64], name[64], hidden[16] = "-", noinfo[16] = "";
	if (sscanf(spec, "%63s %63s %15s %15s", cls, name, hidden, noinfo) < 2)
		abort();
	struct pw_manager_object *o = &objects[n_objects];
	o->type = PW_TYPE_INTERFACE_Node;
	o->id = o->index = 40 + n_objects;
	o->change_mask = PW_MANAGER_OBJECT_FLAG_SOURCE | PW_MANAGER_OBJECT_FLAG_SINK;
	o->props = pw_properties_new(PW_KEY_MEDIA_CLASS, cls, PW_KEY_NODE_NAME, name, NULL);
	struct pw_properties *info_props = pw_properties_copy(o->props);
	if (strcmp(hidden, "-") != 0)
		pw_properties_set(info_props, "plinius.hidden", hidden);
	infos[n_objects].props = &info_props->dict;
	if (strcmp(noinfo, "noinfo") != 0)
		o->info = &infos[n_objects];
	spa_list_append(&manager->object_list, &o->link);
	n_objects++;
}

int main(int argc, char *argv[])
{
	struct pw_manager manager = { 0 };
	struct impl impl = { 0 };
	struct client client = { .impl = &impl, .manager = &manager, .name = "test" };
	spa_list_init(&manager.object_list);
	pw_map_init(&impl.modules, 4, 4);
	for (int i = 1; i < argc; i++) {
		if (strcmp(argv[i], "list") == 0)
			printf("rc %d\n", do_get_info_list(&client, COMMAND_GET_SOURCE_INFO_LIST, 1, NULL));
		else if (strcmp(argv[i], "sinks") == 0)
			printf("rc %d\n", do_get_info_list(&client, COMMAND_GET_SINK_INFO_LIST, 1, NULL));
		else if (strcmp(argv[i], "modules") == 0)
			printf("rc %d\n", do_get_info_list(&client, COMMAND_GET_MODULE_INFO_LIST, 1, NULL));
		else if (strcmp(argv[i], "unknown") == 0)
			printf("rc %d\n", do_get_info_list(&client, COMMAND_GET_SOURCE_INFO, 1, NULL));
		else if (strcmp(argv[i], "events") == 0 || strcmp(argv[i], "remove") == 0) {
			uint32_t type = argv[i][0] == 'e' ? SUBSCRIPTION_EVENT_NEW : SUBSCRIPTION_EVENT_REMOVE;
			for (int j = 0; j < n_objects; j++)
				send_object_event(&client, &objects[j], type);
		} else
			add_object(&manager, argv[i]);
	}
	return 0;
}
"""

# What the phone has: audio-hal-bridge's devices, the role sinks of device-volla-ansuz, a
# Bluetooth headset's microphone
PHONE = [
    "Audio/Sink hal_output", "Audio/Sink hal_earpiece", "Audio/Source hal_input",
    "Audio/Source hal_fm_input true", "Audio/Source hal_headset_input",
    "Audio/Sink loopback.sink.role.multimedia", "Audio/Sink loopback.sink.role.phone",
    "Stream/Output/Audio loopback.sink.role.phone.output",
]


def block(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("pipewire-pulse-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "pipewire" / "src" / "modules"


@pytest.fixture(scope="module")
def pulse(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("pulse-source-list")
    text = (prepared / "module-protocol-pulse/pulse-server.c").read_text()
    code = "\n".join((
        block(text, "static int send_object_event(struct client *client,", "\n}\n"),
        block(text, "struct info_list_data {", "\n};\n"),
        block(text, "static int do_list_info(void *data,", "\n}\n"),
        block(text, "static int fill_listed_source_info(struct client *client,", "\n}\n"),
        block(text, "static int do_info_list_module(void *item,", "\n}\n"),
        block(text, "static int do_get_info_list(struct client *client,", "\n}\n"),
    ))
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    inc = ["-D_GNU_SOURCE", "-I", str(prepared), "-I", str(prepared / "module-protocol-pulse")]
    manager = compile_c(d / "manager.o", [prepared / "module-protocol-pulse/manager.c"],
                        flags=["-c", *inc], pkgs=("libpipewire-0.3",))
    program = compile_c(d / "harness", [src, manager], flags=inc, pkgs=("libpipewire-0.3",))

    def run(*args):
        r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


def listed(lines):
    return [line.split(" ", 1)[1] for line in lines if line.startswith(("source ", "sink "))]


def test_pkgbuild_applies_the_patch():
    text = (PULSE / "PKGBUILD").read_text()
    assert f"patch -Np1 -i ../{PATCH.name}" in text
    assert PATCH.name in text.split("source=(", 1)[1].split(")", 1)[0]


def test_the_phone_lists_only_its_microphones(pulse):
    lines = pulse(*PHONE, "list")
    assert listed(lines) == ["hal_input", "hal_headset_input"]
    assert lines[-2:] == ["reply", "rc 0"]


def test_the_sinks_are_still_listed(pulse):
    assert listed(pulse(*PHONE, "sinks")) == [
        "hal_output", "hal_earpiece", "loopback.sink.role.multimedia",
        "loopback.sink.role.phone"]


def test_no_event_for_a_monitor_or_the_fm_tuner(pulse):
    # The sink's own event stays; its monitor's source event is gone, so is the tuner's
    events = [line for line in pulse(*PHONE, "events") if line.startswith("event")]
    assert events == [
        "event sink new 40", "event sink new 41", "event source new 42",
        "event source new 44", "event sink new 45", "event sink new 46", "event other new 47"]


def test_removal_events_follow_the_same_rule(pulse):
    events = [line for line in pulse(*PHONE[:4], "remove") if line.startswith("event")]
    assert events == ["event sink remove 40", "event sink remove 41", "event source remove 42"]


@pytest.mark.parametrize("value,shown", [("true", False), ("1", False), ("false", True),
                                         ("0", True), ("-", True)])
def test_only_a_true_plinius_hidden_hides_a_source(pulse, value, shown):
    assert listed(pulse(f"Audio/Source tuner {value}", "list")) == (["tuner"] if shown else [])


def test_a_hidden_virtual_source_and_duplex_node(pulse):
    lines = pulse("Audio/Source/Virtual echo true", "Audio/Source/Virtual mic",
                  "Audio/Duplex hidden-duplex true", "Audio/Duplex duplex", "list")
    # A duplex node is a source of its own, not a monitor: listed unless it is hidden
    assert listed(lines) == ["mic", "duplex"]


def test_a_source_without_node_info_is_listed(pulse):
    # The flag is in the node's info: before the info arrives nothing is known to hide
    assert listed(pulse("Audio/Source tuner true noinfo", "list")) == ["tuner"]


def test_hidden_flag_on_a_sink_does_not_hide_the_sink(pulse):
    lines = pulse("Audio/Sink speaker true", "sinks", "list")
    assert listed(lines) == ["speaker"]


def test_other_lists_are_unchanged(pulse):
    assert pulse(*PHONE, "modules") == ["reply", "rc 0"]
    assert pulse("unknown") == [f"rc {-95}"]


def test_named_lookups_keep_every_source(prepared):
    # get_source_info by name or index (pulsesrc device=hal_fm_input, a monitor by index) still
    # fills with fill_source_info, which knows nothing of the list's rule
    text = (prepared / "module-protocol-pulse/pulse-server.c").read_text()
    get_info = block(text, "static int do_get_info(struct client *client,", "\n}\n")
    assert re.search(r"case COMMAND_GET_SOURCE_INFO:\s*sel\.type = pw_manager_object_is_source_or_monitor;"
                     r"\s*sel\.key = PW_KEY_NODE_NAME;\s*fill_func = fill_source_info;", get_info)
    assert "is_unlisted_source" not in block(text, "static int fill_source_info(", "\n}\n")
