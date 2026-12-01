/* The settings of Bluetooth headphones on the device page (plinius-headset's org.plinius.Headset):
 * codec, battery and the phone's equalizer in one group, the headphones' own settings (noise
 * canceling, their equalizer, LDAC, buttons …) in a group named after the maker. Categories
 * other than the codec's open a page of their own. */
#pragma once

#include <adwaita.h>

G_BEGIN_DECLS

/* Fills the two (empty, hidden) groups for the device with this address; a group stays hidden
 * when the service has nothing for it. Calling it again for another device starts over. */
void bluetooth_plinius_headset_show (AdwPreferencesGroup *audio_group,
                                     AdwPreferencesGroup *vendor_group,
                                     AdwNavigationView   *nav,
                                     const char          *address);

/* Empties and hides both groups, stops what is still running */
void bluetooth_plinius_headset_clear (AdwPreferencesGroup *audio_group);

G_END_DECLS
