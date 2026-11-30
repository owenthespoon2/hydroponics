# Build journal: Pi rig

How the Raspberry Pi side of the build came together, step by step, with photos. Newest entries at the bottom. The grow itself is logged in `log/` and `runs/`; this file is only about the electronics and code.

---

## 2026-11-19: First water probe

The parts: the Pi 4 in its red printed case, one DS18B20 waterproof probe (bare red, black and yellow wires), and the 3-wire jumper lead from the probe's adapter board.

![Probe parts before wiring](images/2026-11-19-probe-before-wiring.jpg)

The probe needs a 4.7 kΩ pull-up resistor on its data line. The small "PlugableTerminal V1738" adapter board has one built in, so no soldering is needed. The probe's wires go into the green screw terminal (yellow to DAT, red to VCC, black to GND), and the adapter's header goes to the Pi:

| Adapter | Pi pin |
| :--- | :--- |
| VCC | Pin 1 (3.3 V) |
| DAT | Pin 7 (GPIO 4) |
| GND | Pin 9 (GND) |

![Probe wired to the Pi](images/2026-11-19-probe-wired.jpg)

On the Pi: added `dtoverlay=w1-gpio` to `/boot/firmware/config.txt` and rebooted. The probe showed up straight away as `28-000000d3a8fa`, reading 15.06 °C in the room. Holding the tip in a hand pushed it past 27 °C, so it reads live.

Software: `firmware/pi-thermostat/ds18b20.py` (reader) and `read_temp.py` (prints every probe every 2 s). Written by a Sonnet worker from the task board in 42 s, 10 tests.

Workflow set up the same day: the AI supervisor kit (Opus plans and checks, Sonnet and Haiku workers do the code and commands), and SSH key login so workers can reach the Pi without a password.

---

## 2026-11-20: Camera and live view

The Raspberry Pi Camera Module V2.1 (Sony IMX219 sensor). First attempt: not detected. The ribbon was in the **DISPLAY** slot (by the USB-C power port), not the **CAMERA** slot (between the micro-HDMI ports and the audio jack). Easy mistake: the two connectors look the same.

![Camera ribbon in the wrong slot](images/2026-11-20-camera-wrong-slot.jpg)

Moved to the CAMERA slot, silver contacts facing the HDMI ports: detected as `imx219`, and `rpicam-still` took a photo.

Then a live view, `firmware/timelapse-cam/live_view.py`: a small web server on the Pi that streams the camera with the probe temperature on top. Open `http://hydro-pi.local:8000` on any computer at home. It uses only what ships with Raspberry Pi OS (`rpicam-vid` plus Python's standard library), so nothing had to be installed. Written by a Sonnet worker in 56 s, 4 tests.

![Live view on the PC, with the camera and probe on the desk](images/2026-11-20-live-view.jpg)

---

## Parts waiting for their turn

The heater switching parts, for when the heater arrives:

![2-channel relay module BTE13-003](images/relay-2ch-bte13-003.jpg)

Two JQX-3F 5 V relays (contacts 10 A at 30 V DC, plenty for a 2 A heater), PC817 optocouplers on the inputs, and a jumper that separates the relay-coil supply (RVcc) from the logic supply (Vcc).

![USB-A female breakout boards](images/usb-a-breakouts.jpg)

USB-A female breakouts (VBUS, D−, D+, GND), for plugging the heater's USB lead into the relay circuit.

Maybe later:

![HC-SR04 ultrasonic distance sensor](images/hc-sr04.jpg)

HC-SR04 ultrasonic sensor: a possible water-level sensor for a bigger reservoir. Its Echo pin outputs 5 V, so it needs a voltage divider before it goes to a Pi pin.

![DHT11 temperature and humidity module](images/dht11-module.jpg)

DHT11 module: air temperature and humidity around the plants.

---

## 2026-11-20: Camera controls, reboot and shutdown from the page

The live view page now has controls under the video (field of view, resolution, frame rate, brightness, contrast, saturation, sharpness, exposure, white balance, flip) and **Reboot** / **Shut down** buttons, so the Pi no longer needs SSH for everyday use. Settings are remembered on the Pi.

The page is a separate file (`firmware/timelapse-cam/web/index.html`) that talks to the Pi through a small JSON API, documented in [live-view-api.md](live-view-api.md), so it can move to the personal website later. A systemd service (`hydro-live-view`) starts the page at boot: a reboot from the page brings it back by itself in about 45 seconds.

Written by Sonnet workers (T4, T5) in about 3 minutes, 28 tests.

---

## 2026-11-20: Relay wired and working

The 2-channel relay module, wired to the Pi through a screw-terminal strip. The Vcc/RVcc jumper is off, so the relay's logic side runs at 3.3 V and its coils at 5 V. In1 goes to GPIO 5 (pin 29); In2 is unused.

![Relay, Pi and terminal strip](images/2026-11-20-relay-wired.jpg)

![Relay headers: jumper removed, RVcc and Gnd on the left, Gnd, In1 and Vcc on the right](images/2026-11-20-relay-header.jpg)

![Wires on the Pi header](images/2026-11-20-relay-pi-pins.jpg)

Tests:
- At boot GPIO 5 is pulled HIGH, so the relay stays **off** while the Pi starts.
- Switched from the command line three times: three clicks. It is **active-low** (pin LOW = relay on).
- A **Relay 1** button on the live view page (T6, Sonnet): red when on, a 10-minute auto-off countdown, and the relay turns off when the page service stops, even mid-test (checked by stopping the service with the relay on).

To do: fix the Pi's power supply (it reports under-voltage), add `gpio=5=op,dh` to `config.txt` as a second boot-safety layer, a USB load test through NO/COM, then the heater.

---

## 2026-11-30: False probe readings, safer heater code, off the breadboard

The heater had been running through a breadboard since 24 November. With the relay commanded on almost all the time, the water only held about 16 to 18 °C against a 21 °C target. Plugged straight into 5 V it rose from 16.75 to 18 °C in about an hour. The heater leads were then moved from the breadboard to wire blocks, fed from a battery bank showing 5 to 6 W. Whether that setup warms the water better is not known yet.

The log also showed a fault on 26 November, 14:54 to 15:40: the probe kept dropping out and reading exactly 0 °C, and a ghost probe appeared with an id one bit away from the real one. Both point to a bad 1-Wire contact (check the probe's screw terminals and jumpers). The thermostat believed the zeros and kept heating.

Changed in the code (on the Pi since 20:49 that evening):
- Exactly 0 °C counts as no reading, and a missing reading turns the heater off at once (it used to wait 2 minutes).
- A jump of more than 3 °C is not believed until it holds steady for 60 s.
- The thermostat stays with one probe id, so a ghost cannot take over.
- A failed "off" is retried, and the service switches the pin off if the program is killed.

Tested on the Pi, with the heater off the relay: killing the program switched the pin off within about 1 s, and removing the probe in software switched it off within about 5 s. Both recovered by themselves. Not tested: pulling the real probe wire, and zeros from a bad contact (covered by unit tests only). At that point the Pi still reported under-voltage (`throttled=0x50005`).

None of this covers the whole Pi freezing with the relay on. The heater's own cutoffs still have to be tested.

No photos of this step yet: the wire blocks still need one.

Later that evening the Pi dropped off the network. Pulling its power at 20:52 had emptied both saved network files (0 bytes), so Wi-Fi was gone; program files and settings were intact. It now runs on Ethernet. Lesson: shut down from the page before unplugging. With the Pi's power wire replaced there were no under-voltage warnings in the first 5 minutes after boot, including 90 s of camera streaming (`throttled=0x0`; it was `0x50005`). The probe is reconnected and gave no dropouts in 90 s; it has not had a wiggle test.

State at the end of the day: the heater is plugged straight into 5 V, with no thermostat control, and the relay wires are off. The water was about 20.2 °C at 22:00.
