# gsd-sharing (org.gnome.SettingsDaemon.Sharing) and gnome-user-share's schema for the tests of
# File Sharing on Remote Access (test_gcc_file_sharing.py, test_gcc_desktop_vnc.py).

SHARING = "org.gnome.SettingsDaemon.Sharing"
SHARING_PATH = "/org/gnome/SettingsDaemon/Sharing"
# As gnome-settings-daemon's plugins/sharing/gsd-sharing-manager.c
SHARING_XML = """<node><interface name='org.gnome.SettingsDaemon.Sharing'>
 <property name='CurrentNetworkName' type='s' access='read'/>
 <property name='CurrentNetwork' type='s' access='read'/>
 <property name='CarrierType' type='s' access='read'/>
 <property name='SharingStatus' type='u' access='read'/>
 <method name='EnableService'><arg name='service_name' direction='in' type='s'/></method>
 <method name='DisableService'><arg name='service_name' direction='in' type='s'/>
  <arg name='network' direction='in' type='s'/></method>
 <method name='ListNetworks'><arg name='service_name' direction='in' type='s'/>
  <arg name='networks' direction='out' type='a(sss)'/></method>
</interface></node>"""
# gnome-user-share's schema (data/org.gnome.desktop.file-sharing.gschema.xml)
SCHEMA = "org.gnome.desktop.file-sharing"
SCHEMA_XML = """<schemalist>
  <schema id="org.gnome.desktop.file-sharing" path="/org/gnome/desktop/file-sharing/">
    <key name="require-password" type="s">
      <choices><choice value="never"/><choice value="on_write"/><choice value="always"/></choices>
      <default>'never'</default>
    </key>
  </schema>
</schemalist>
"""
# gnome-settings-daemon's: the networks a sharing service is on, relocatable
# (data/org.gnome.settings-daemon.plugins.sharing.gschema.xml.in)
SERVICE_SCHEMA = "org.gnome.settings-daemon.plugins.sharing.service"
SERVICE_SCHEMA_XML = """<schemalist>
  <schema id="org.gnome.settings-daemon.plugins.sharing.service">
    <key name="enabled-connections" type="as">
      <default>[]</default>
    </key>
  </schema>
</schemalist>
"""


def listed(networks):
    """ListNetworks' reply: [(uuid, name, carrier type)]"""
    inner = ", ".join(f"({u!r}, {n!r}, {c!r})" for u, n, c in networks)
    return f"(@a(sss) [{inner}],)"


__all__ = ["SHARING", "SHARING_PATH", "SHARING_XML", "SCHEMA", "SCHEMA_XML", "SERVICE_SCHEMA",
           "SERVICE_SCHEMA_XML", "listed"]
