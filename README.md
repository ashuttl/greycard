# greycard

A calibrator for a laptop screen with a color cast, in the terminal, for
Hyprland. You look at test patterns and adjust until they look right. There is
no colorimeter involved.

```
greycard            # calibrate
greycard off        # drop the correction, to compare
greycard on         # put it back
greycard status     # what is saved, and whether it is applied
greycard remove     # stop applying it, and unhook it from startup
```

Install from a clone with `uv tool install --editable .`. It needs Python 3.10
and nothing else.

## What it corrects

Cheap panels miss neutral grey. Usually they miss along the green–magenta
axis, and that is the one axis a night-light tool cannot reach: those shift
between blue and amber. It is why turning on night mode never fixes a green
screen.

greycard has two steps, and the screen responds as you adjust.

**Grey balance** puts a row of greys on screen, from white down to near black.
The left and right arrows move between green and magenta, up and down between
warm and cool. Space bypasses the correction so you can see what you started
with, which is the key that tells you when to stop.

**Gamma** shows a dithered field with a solid patch in the middle. Half the
field's pixels are black and half are white, so it emits half of white's
light — a fixed reference no gamma ramp can move. The patch in the middle sits
at the value that should be half the light on a display at gamma 2.2. Trim
until the patch disappears and the display is at 2.2.

Squint at the field, or lean back, or make your terminal font small, until the
texture blends into flat grey. If it stays visibly striped, press `d` to try
another pattern; how well each one blends depends on the font.

Both color axes are limited to about 18% on the worst-affected channel. Real
panel errors are a few percent. Past that you are making an effect rather than
a calibration.

## Guided mode

`greycard --guided` asks you to compare instead of to judge. It shows five
greys, you pick the most neutral, and the spread narrows each round until you
cannot choose. It is slower and more accurate.

The difference matters more than it sounds. Picking the most neutral of five
is a task eyes are good at. Deciding whether one grey on its own *is* neutral
is a task eyes are bad at, and it is what a single slider asks of you.

Two things keep the comparison honest. The candidates are drawn into the
patches themselves rather than applied to the screen, because a compositor can
only wear one correction at a time. And each candidate is rescaled in linear
light to the same luminance as the others, so they differ in color and nothing
else — otherwise the brightest patch wins every time.

## How the correction is applied

A small process, `greycard daemon`, holds the gamma ramps for the session over
`wlr-gamma-control`, and starts with Hyprland. This is how gammastep,
wl-gammarelay and hyprsunset all work.

The tidier-sounding alternative is an ICC profile with a `vcgt` tag named in a
monitor rule, which needs no running process. greycard still writes that
profile, but it cannot be what applies the correction, for two reasons in
Hyprland 0.56:

- Changing a monitor's ICC does not refresh the gamma ramps.
  `CMonitor::updateVCGTRamps()` is reachable only from the hard apply path,
  and an ICC-only change compares as a soft mismatch. The profile is read, its
  errors are reported, and the screen does not change. Making one take effect
  means forcing a real change of resolution or scale, which is visible, and
  which anything that saves your monitor layout may then write back into your
  config as a preference.
- While an ICC owns a monitor's ramps, Hyprland refuses gamma control
  outright, so the two mechanisms cannot take turns without that same dance.

The daemon avoids both and never touches your display settings. The cost is a
sleeping process; if it dies, so does the correction.

## Omarchy

`omarchy/omarchy-menu.jsonc` holds three rows to paste into
`~/.config/omarchy/extensions/omarchy-menu.jsonc`. They turn the built-in
Monitors item into a submenu holding its usual config editor and greycard.
Nothing is added to the bar.

## Where things go

| | |
|---|---|
| Calibration | `~/.local/share/greycard/calibration.json` |
| ICC export | `~/.local/share/greycard/profile.icc` |
| Autostart | a managed block in `~/.config/hypr/autostart.lua` |

`autostart.lua` is backed up before the block is added, and `greycard remove`
takes it out again.

The ICC export is not wired to anything. It is there for color-managed
applications, and so there is something to compare against if you ever measure
the display properly.

## What it cannot do

This corrects the white point, which is what a cast is. It cannot correct
gamut. If a panel's blue primary is weak, blues stay weak, and no gamma ramp
can invent them.

That needs a measured profile and a colorimeter. If you buy one, `displaycal`
or `argyllcms` will produce an ICC with a `vcgt` tag alongside a real
characterization of the display, and the ramps from it can be loaded the same
way. greycard is the answer that costs nothing.

## License

MIT.
