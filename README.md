# Homeassistant E3DC S10 - Git Version

This integration will interface with the E3DC Storage systems supporting the RCSP
protocol. Its a heavily modified Fork of torbennehmers [hacs-e3dc](https://github.com/torbennehmer/hacs-e3dc).


## Disclaimer

This integration is provided without any warranty or support by E3DC
. I do not take responsibility for any problems it may cause in
all cases. Use it at your own risk.

## Installation

The recommend way to install this extension is using Marketplace. If you want more
control, use the manual installation method.

### Marketplace Installation

1. Go to *Marketplace -> Integrations*
1. Click the Triple-Dot menu on the top right and select *Custom Repositories*
1. Set `https://github.com/sdoering/e3dc-S10.git` as repository name for
   the category *Integrations*
1. Open the repository (it will be displayed by default), select *Download* and
   confirm it
1. Restart Home Assistant
1. In the HA UI go to *Configuration -> Integrations* click "+" and search for
   "E3DC Remote Storage Control Protocol (Git)"

## Configuration

Once you add the integration, you'll be asked to authenticate yourself for a
local connection to your E3DC.

- **Username:** Your E3DC portal user name
- **Password:** Your E3DC portal password
- **Hostname:** The Hostname or IP address of the E3/DC system
- **RSCP Password:** This is the encryption key used in RSCP communications. You
  have to set on the device under *Main Page -> Personalize -> User profile ->
  RSCP password.*

### RSCP configuration

Right now, the integration will use the default configuration provided by
pye3dc. Additional PVIs, powermeters or batteries not covered yet by an option
flow. You can find details about these options at the [pye3dc
readme](https://github.com/fsantini/python-e3dc#configuration). 


## my-PV heater

If your E3DC controls an AC ELWA or AC THOR from my-PV, each of them shows up as a
device named *my-PV heater*. The integration only talks to the E3DC, never to the heater
itself. Therefore, it has to be set up on the display of the E3DC first
(*Smart-Funktionen -> Smart Home -> my-PV*).

| Entity | Description |
| --- | --- |
| Water temperature, Power, Maximum temperature, Status | Values reported by the heater. The maximum temperature can only be changed on the heater itself. |
| Control by E3DC (switch) | Turns the control by the E3DC on or off . |
| Surplus mode (select) | Which power is used for heating: power that would be fed in , power that would be curtailed  or no surplus at all . |
Boost 15 minutes, Stop boost (buttons) | Heats with full power, regardless of the surplus. |
|Active time windows | Number of active time windows of the, all windows are listed in its attributes. 

The service `mypv_boost` starts a boost of up to 240 minutes, a duration of zero stops
it. `mypv_set_window` changes one of the existing time windows, for example its minimum
temperature (35 to 65 °C). Both the boost and the time windows may draw power from the
grid or the battery.


## Upstream source

The extension is based on [Python E3DC
library](https://github.com/fsantini/python-e3dc) from @fsantini. The general considerations mentioned in his project do apply to this integration.
