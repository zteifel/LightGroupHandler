# LightGroupHandler — Calibrated Light Groups

**v0.3.6 development preview.** A custom Home Assistant integration for calibrated brightness control of dimmable light groups. Configure it visually inside the Companion app or browser.

## Installation

1. Back up your Home Assistant configuration.
2. In Home Assistant 2026.11 or newer, open **Settings → Marketplace → Add from link**. Paste `https://github.com/zteifel/LightGroupHandler`, choose Integration if asked, add and install.
3. On older versions with HACS, open HACS → Custom repositories, add the same URL with category Integration, and download.
4. Restart Home Assistant, then go to **Settings → Devices & services → Add integration → Calibrated Light Groups**.
5. Sign in as an administrator and open **Calibrated Lights** in the sidebar. If the sidebar is stale, reload the browser or Companion app.

## Create and calibrate a group

- Select Create light group, give it a name, and choose individual dimmable lights or import the members of an existing light group. Existing groups and scenes are not modified.
- Choose between 2 and 12 calibration points. Five points (1, 10, 25, 50, 100%) are provided by default. Change their positions to concentrate precision at lower brightness. Added points use the existing interpolation curve; removed points require confirmation.
- Start live editing. The selected calibration point is applied automatically. This captures the physical lights' current state for restoration. Calibration can turn lights on; sliders send throttled commands while dragging.
- Load a calibration point, adjust each lamp until the room looks balanced, and optionally capture current brightness. Repeat at each point.
- Use Test dimming to preview the interpolated result. The active-only preview uses the lights that were on at session start.
- Save group to store the curves and request restoration of the original light state. On inactivity the server attempts restoration after 15 minutes. A restart during calibration can prevent restoration.

## Zero brightness, color and white temperature (0.3.x)

Each individual light or child group can now have an output of 0% at any master calibration point. Zero turns the light off. A positive interpolation output is at least 1%. Lights already on that are turned off by the curve are remembered in memory, so raising the master can restore them. Lights independently off before dimming stay off. Explicit group Off clears that group's temporarily suppressed lights. If every active light is suppressed, the virtual group remains logically on so its slider still works. A restart clears temporary suppression; an off command to an already-off physical light cannot reliably be distinguished from its existing off state. Overlapping separately controlled groups share this temporary state.

For each physical light, choose Unchanged, Color (hue/saturation via a color picker), or White temperature (Kelvin), according to its reported capabilities. Capture stores brightness including zero for off lights and color for lights that are on. Off lights retain their existing color calibration. Temperature is interpolated in Kelvin; hue follows the shorter arc, and saturation is interpolated linearly. Between different color modes (including Unchanged), the closest calibration point's mode is used, not a cross-mode blend. Color and brightness are sent together; temperature is limited to the supported device range. Child groups apply their own per-light color profiles when their master level changes. Existing groups without color data remain brightness-only.

## Nested groups (new in 0.2.0)

Create and save room groups first. Then create a new group such as Upstairs and select Movie room, Office and Bedroom from the group member list. Child group names have a (group) suffix. You can combine physical lights and calibrated groups, and nest more than two levels. Child membership changes are picked up automatically. Existing v0.1.x groups require no migration.

New child curves default to the parent calibration point percentages (identity/pass-through). Keep them unchanged to pass the parent brightness through, or live-calibrate each child master level independently. The final physical brightness is obtained by composing each level of interpolation. Only active physical lights (including temporarily suppressed lights) are targeted by normal dimming, so independently inactive rooms remain off. Live calibration may turn lights on; original physical states and descendant master levels are restored on exit, best effort.

Circular references and overlapping physical lights within a hierarchy are rejected, including when a child is subsequently edited. Remove references in parents before deleting a child. A parent uses stable group IDs even if a child's entity is renamed. The group editor shows direct child names; use Edit to change the hierarchy.

## Dashboard

Each saved group creates a standard light entity, such as `light.living_room_calibrated` (check the actual entity ID). For example:

```yaml
type: tile
entity: light.living_room_calibrated
features_position: inline
features:
  - type: light-brightness
```

Dimming targets only individual lights already on. Every light has its own piecewise-linear curve; levels outside the first/last point are clamped. A brightness command while all members are independently off is a no-op; explicit On restores the previously active members, or all eligible members if none are remembered. Explicit Off turns off the active members. Master level is the last requested level, not an inverse estimate from individual lights. Groups and curves are persisted locally. There are no external services.

## Limitations and testing

This is an experimental development release, not a production-validated integration. The original source package was checked with Python and JavaScript syntax tests, interpolation/targeting unit tests and a simulated browser workflow. Actual Home Assistant, Marketplace and physical lights have not been tested. Start with two or three lights. Color and white temperature support depends on the physical light's reported capabilities. External automations or manual commands may interfere with calibration or active-light targeting. Restoration is best-effort. The editor requires administrator access.

If installation fails or a light does not respond, check Settings → System → Logs for messages from calibrated_light_groups and report the HA version, installation method and error at https://github.com/zteifel/LightGroupHandler/issues.

### Color controls missing?
In v0.3.1, the sidebar header shows UI v0.3.1 and the group list shows the backend version. Open a room containing physical lights (not only child groups), choose Edit and scroll to Live calibration. Color and Kelvin controls are always displayed for physical lights, and unsupported controls are disabled with the device's reported modes listed. Changing the picker or Kelvin activates that mode. Set brightness above zero to see live color changes. If the editor version is old, redownload the integration from the main branch, restart Home Assistant and reload the Companion app frontend. If both versions are correct but a compatible control is disabled, inspect the physical light's supported_color_modes in Developer Tools → States.

## 0.3.2: simpler editor and dimming diagnostics
New groups start at 1, 10, 25, 50 and 100%. Existing calibration positions are not modified; Default positions explicitly moves existing points while retaining their outputs. Color and Kelvin controls are hidden unless their mode is selected, and capture only updates color for already-selected matching modes. The group setting Only dim active lights defaults on for old and new groups. Turn it off if you intentionally want master dimming to switch on all members. Parent commands use the parent's setting for the entire hierarchy. Use Dimming status on the group list after moving the normal slider to inspect every resolved physical light, its target, and whether it was skipped or sent a command. Physical light commands are now dispatched sequentially with individual error handling and brightness-only fallback if a color command fails. A successful service call is not a hardware acknowledgement. Restart clears diagnostics.

## 0.3.3: switch-based lights
Light entities with Home Assistant's onoff color mode, including Switch as X / Show as light helpers, can now be members. Raw switch entities are intentionally not listed. Each calibration point has an On/Off checkbox instead of a dimmer; new switch-based members default to On at every point. Between an Off and an On point the output switches at the midpoint (rounded to the integer master range). Runtime, preview and live adjustment use plain light.turn_on/light.turn_off with no brightness or color arguments for these entities. Capture records On as 100% and Off as 0%. Active-only rules still apply: independently off lights remain off; lights turned off by calibration may return on as the master rises. Existing groups are unchanged.

## 0.3.4: explicit group power control
Explicit On now targets every available member at the current calibrated master level by default, even if the group is partly on. Zero calibration outputs remain off. Enable Restore previously active lights on group On in group settings to recover the former subset behavior. Only dim active lights still controls brightness commands independently. Explicit Off sends a separate off command to every available physical member and clears temporary suppression, even for an already-off group. The Dimming status panel now distinguishes On, Off and Dim operations. A brightness-bearing light.turn_on command is still treated as dimming, so a native card that combines power with brightness may follow the slider rule; use plain light.turn_on to explicitly power the group on. Existing calibration points and entity IDs are retained.

## 0.3.5: slow lights no longer hold up a group
Commands now go to all physical lights of a group at the same time instead of one after another. Each light is sent one command at a time and keeps at most one waiting: while a light is still answering, a newer command for it replaces an older one that has not been sent yet, so a slow light skips to the latest level instead of working through every step. A group command returns after at most half a second. Lights that have not answered by then finish in the background, and a failure after that point is written to the log instead of being returned to the caller. Groups no longer wait for each other, and a group's on/off state counts commands that are still on their way. A light that does not answer within 30 seconds is given up, so later commands still reach it. Dimming status can now also show Waiting for the light and Replaced by a newer command. Live calibration uses the same per-light queues. Calibration curves, settings and entity IDs are unchanged.

The tests that need Home Assistant run with `python -m pytest` and pytest-homeassistant-custom-component. The others still run with `python -m unittest discover -s tests`.

## 0.3.6: Home Assistant 2027.2 compatibility
The light entity no longer uses the attribute name `group`, which Home Assistant now reserves for its own group support and would have rejected from 2027.2. Nothing else changes: saved groups, calibration curves, entity IDs and state attributes are the same.
