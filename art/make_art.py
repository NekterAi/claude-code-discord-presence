#!/usr/bin/env python3
"""Original pixel art for the Claude Code Discord presence card. Needs Pillow.

Every picture is drawn from the grids and rectangles written in this file,
on a 32 x 32 grid, then scaled up with nearest neighbour so it stays crisp.
No image file is loaded, downloaded, traced or copied.

    python make_art.py        writes every file into the folder this script is in

Files written (the name without the extension is the Discord asset key):

    claude_working.png  claude_thinking.png  claude_waiting.png  claude_idle.png    1024 x 1024 stills
    claude_working.gif  claude_thinking.gif  claude_waiting.gif  claude_idle.gif    512 x 512, looping
    badge_20x.png  badge_5x.png  badge_claude.png                                   512 x 512 plan badges
    badge_working.png  badge_thinking.png  badge_waiting.png  badge_idle.png        512 x 512 state badges
    contact_sheet.png                                                               everything, with card size previews

This script is only for making the art. presence.py never imports it.
"""

import os
import sys

from PIL import Image, ImageDraw, ImageFont

GRID = 32
HERE = os.path.dirname(os.path.abspath(__file__))
STATES = ("working", "thinking", "waiting", "idle")


def rgb(text):
    text = text.lstrip("#")
    return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))


# Mascot
ORANGE = rgb("E07B4F")
ORANGE_GLOW = rgb("F3A57E")
ORANGE_SLEEP = rgb("C96A45")
EYE = rgb("21140F")
# Laptop
LID = rgb("464C63")
LID_EDGE = rgb("7E86A6")
LID_SHADE = rgb("353A4D")
BASE = rgb("9AA1BC")
BASE_EDGE = rgb("C9CEE0")
BASE_NOTCH = rgb("6B7290")
LOGO = rgb("FFD166")
LOGO_DIM = rgb("C9A24A")
LOGO_OFF = rgb("5A6079")
# Desk and extras
DESK = rgb("2C2939")
DESK_EDGE = rgb("3F3B52")
CYAN = rgb("7FD7FF")
CYAN_DIM = rgb("3E7FA3")
WHITE = rgb("F6F3EC")
BUBBLE_SHADE = rgb("CFCBDD")
DOT = rgb("35314A")
DOT_DIM = rgb("BDB8CE")
ALERT = rgb("E5484D")
SLEEP_Z = rgb("A9BEFF")
STAR = rgb("E9EDFF")
STAR_DIM = rgb("6F78A8")
MOON = rgb("F4E7B0")

BACKGROUND = {
    "working": rgb("1B1928"),
    "thinking": rgb("1A1D33"),
    "waiting": rgb("2A1C2B"),
    "idle": rgb("0F1424"),
}

# frames, milliseconds per frame, and the frame used for the still picture
ANIMATION = {
    "working": (12, 110, 0),
    "thinking": (12, 230, 10),
    "waiting": (10, 170, 0),
    "idle": (12, 320, 10),
}

GLYPHS = {
    "<": ("..#", ".#.", "#..", ".#.", "..#"),
    "/": ("..#", "..#", ".#.", "#..", "#.."),
    ">": ("#..", ".#.", "..#", ".#.", "#.."),
    "z3": ("###", ".#.", "###"),
    "z4": ("####", "..#.", ".#..", "####"),
    "z5": ("#####", "...#.", "..#..", ".#...", "#####"),
    # badge lettering, 7 wide, 12 tall, two cell strokes
    "2": (".#####.", "#######", "##...##", ".....##", ".....##", "....###",
          "...###.", "..###..", ".###...", "###....", "#######", "#######"),
    "0": (".#####.", "#######", "##...##", "##...##", "##...##", "##...##",
          "##...##", "##...##", "##...##", "##...##", "#######", ".#####."),
    "5": ("#######", "#######", "##.....", "##.....", "######.", "#######",
          ".....##", ".....##", ".....##", "##...##", "#######", ".#####."),
    "x": (".......", ".......", ".......", ".......", "##...##", "##...##",
          "###.###", ".#####.", ".#####.", "###.###", "##...##", "##...##"),
    "chevron": ("###.....", ".###....", "..###...", "...###..", "....###.", ".....###",
                "....###.", "...###..", "..###...", ".###....", "###....."),
    "Z": ("############", "############", "........####", ".......####.", "......####..",
          ".....####...", "....####....", "...####.....", "..####......", ".####.......",
          "############", "############"),
}


class Canvas(object):
    """A 32 x 32 grid of colours. None is transparent."""

    def __init__(self, fill=None):
        self.cells = [[fill] * GRID for _ in range(GRID)]

    def put(self, x, y, color):
        if 0 <= x < GRID and 0 <= y < GRID:
            self.cells[y][x] = color

    def rect(self, x0, y0, x1, y1, color):
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                self.put(x, y, color)

    def glyph(self, x, y, name, color):
        for dy, row in enumerate(GLYPHS[name]):
            for dx, mark in enumerate(row):
                if mark == "#":
                    self.put(x + dx, y + dy, color)

    def image(self, scale):
        small = Image.new("RGBA", (GRID, GRID), (0, 0, 0, 0))
        small.putdata([(0, 0, 0, 0) if cell is None else cell + (255,)
                       for row in self.cells for cell in row])
        return small.resize((GRID * scale, GRID * scale), Image.NEAREST)


# --------------------------------------------------------------------------
# The scene: the mascot behind a laptop
# --------------------------------------------------------------------------

def draw_bubble(canvas, x0, y0, x1, y1):
    canvas.rect(x0 + 1, y0, x1 - 1, y1, WHITE)
    canvas.rect(x0, y0 + 1, x1, y1 - 1, WHITE)
    canvas.rect(x0 + 1, y1, x1 - 1, y1, BUBBLE_SHADE)


def scene(state, frame=0):
    """One frame of one state, as a Canvas."""
    canvas = Canvas(BACKGROUND[state])
    body_top = 9
    body_color = ORANGE
    left_arm = right_arm = 14
    right_arm_x = 25
    logo = LOGO
    blink = False
    glow_rows = ()

    if state == "working":
        eye_x, eye_y = (11, 19), 13                    # looking down at the screen
        left_arm, right_arm = (14, 15) if frame % 2 == 0 else (15, 14)
        glow_rows = (17, 18) if frame % 4 < 2 else (18,)
        logo = LOGO if frame % 6 < 3 else LOGO_DIM
        blink = frame in (8, 9)
        lift = 2 if frame % 12 < 6 else 1
        canvas.glyph(10, lift, "<", CYAN)
        canvas.glyph(14, lift, "/", CYAN)
        canvas.glyph(18, lift, ">", CYAN)
        for x, phase, color in ((2, 0, LOGO), (29, 3, CYAN), (3, 6, CYAN), (28, 8, LOGO),
                                (1, 10, WHITE), (30, 5, WHITE)):
            step = (frame + phase) % 12
            y = 25 - int(step * 1.5)
            canvas.put(x, y, color if step < 8 else CYAN_DIM)
    elif state == "thinking":
        eye_x, eye_y = (12, 20), 11                    # looking up at the thought
        logo = LOGO_DIM
        blink = frame == 5
        draw_bubble(canvas, 17, 0, 30, 6)
        lit = (frame // 3) % 4
        for index, x in enumerate((20, 23, 26)):
            canvas.rect(x, 3, x + 1, 4, DOT if index < lit else DOT_DIM)
        canvas.rect(20, 7, 21, 8, WHITE)               # the small bubble on the way up
    elif state == "waiting":
        eye_x, eye_y = (11, 19), 12                    # looking at you
        blink = frame == 7
        if frame % 4 < 2:
            right_arm, right_arm_x = 9, 25             # waving
        else:
            right_arm, right_arm_x = 10, 26
        bounce = 1 if frame % 4 >= 2 else 0
        draw_bubble(canvas, 19, bounce, 28, bounce + 7)
        canvas.rect(19, bounce + 8, 20, bounce + 8, WHITE)     # the tail, toward the head
        canvas.rect(23, bounce + 1, 24, bounce + 4, ALERT)
        canvas.rect(23, bounce + 6, 24, bounce + 6, ALERT)
    else:                                              # idle: asleep
        body_top = 10 if frame % 12 < 6 else 11        # slow breathing
        body_color = ORANGE_SLEEP
        eye_x, eye_y = (11, 19), body_top + 2
        left_arm = right_arm = body_top + 6
        logo = LOGO_OFF
        blink = True
        for index, (x, y) in enumerate(((3, 12), (9, 3), (14, 6), (29, 9), (1, 20), (30, 16))):
            canvas.put(x, y, STAR if (frame + index * 5) % 12 >= 3 else STAR_DIM)
        canvas.rect(3, 2, 6, 7, MOON)                  # a crescent moon
        canvas.rect(2, 3, 2, 6, MOON)
        canvas.rect(5, 2, 7, 5, BACKGROUND[state])
        stage = (frame // 3) % 4
        if stage >= 1:
            canvas.glyph(17, 6, "z3", SLEEP_Z)
        if stage >= 2:
            canvas.glyph(21, 3, "z4", SLEEP_Z)
        if stage >= 3:
            canvas.glyph(26, 0, "z5", SLEEP_Z)

    canvas.rect(0, 30, 31, 31, DESK)
    canvas.rect(0, 30, 31, 30, DESK_EDGE)

    # the mascot: a blocky body, two arm nubs, two eyes
    canvas.rect(8, body_top, 23, body_top, body_color)
    canvas.rect(7, body_top + 1, 24, 22, body_color)
    canvas.rect(5, left_arm, 6, left_arm + 2, body_color)
    canvas.rect(right_arm_x, right_arm, right_arm_x + 1, right_arm + 2, body_color)
    for row in glow_rows:                              # light from the screen
        canvas.rect(8, row, 23, row, ORANGE_GLOW)
    for x in eye_x:
        if blink:
            canvas.rect(x - (1 if state == "idle" else 0), eye_y + 2, x + 1, eye_y + 2, EYE)
        else:
            canvas.rect(x, eye_y, x + 1, eye_y + 2, EYE)

    # the laptop, seen from behind
    canvas.rect(5, 20, 26, 27, LID)
    canvas.rect(6, 19, 25, 19, LID_EDGE)
    canvas.rect(5, 27, 26, 27, LID_SHADE)
    canvas.rect(15, 22, 16, 23, logo)
    canvas.rect(3, 28, 28, 29, BASE)
    canvas.rect(3, 28, 28, 28, BASE_EDGE)
    canvas.rect(14, 28, 17, 28, BASE_NOTCH)
    return canvas


# --------------------------------------------------------------------------
# Badges for the small round image
# --------------------------------------------------------------------------

def disc(fill, ring):
    canvas = Canvas(None)
    for y in range(GRID):
        for x in range(GRID):
            distance = ((x - 15.5) ** 2 + (y - 15.5) ** 2) ** 0.5
            if distance <= 15.7:
                canvas.put(x, y, ring if distance > 14.3 else fill)
    return canvas


def lettering(canvas, text, color, gaps=None):
    widths = [len(GLYPHS[char][0]) for char in text]
    gaps = gaps or [1] * (len(text) - 1)
    x = (GRID - sum(widths) - sum(gaps)) // 2
    for index, char in enumerate(text):
        canvas.glyph(x, 10, char, color)
        x += widths[index] + (gaps[index] if index < len(gaps) else 0)


def badge(name):
    if name == "20x":
        canvas = disc(rgb("7A5AF8"), rgb("4B33B5"))
        lettering(canvas, "20x", WHITE, gaps=[1, 2])
    elif name == "5x":
        canvas = disc(rgb("17A398"), rgb("0E6F68"))
        lettering(canvas, "5x", WHITE, gaps=[3])
    elif name == "claude":
        canvas = disc(ORANGE, rgb("B4572F"))
        canvas.rect(9, 11, 12, 18, EYE)
        canvas.rect(19, 11, 22, 18, EYE)
    elif name == "working":
        canvas = disc(rgb("2FA366"), rgb("1E7046"))
        canvas.glyph(6, 9, "chevron", WHITE)
        canvas.rect(16, 19, 25, 21, WHITE)
    elif name == "thinking":
        canvas = disc(rgb("6A62E6"), rgb("463FB0"))
        for x in (5, 13, 21):
            canvas.rect(x, 13, x + 5, 18, WHITE)
    elif name == "waiting":
        canvas = disc(rgb("F5B233"), rgb("B77A10"))
        canvas.rect(13, 5, 18, 18, rgb("3A2400"))
        canvas.rect(13, 22, 18, 26, rgb("3A2400"))
    else:                                              # idle
        canvas = disc(rgb("4C5678"), rgb("2F3650"))
        canvas.glyph(10, 10, "Z", WHITE)
    return canvas


PLAN_BADGES = ("20x", "5x", "claude")
STATE_BADGES = ("working", "thinking", "waiting", "idle")


# --------------------------------------------------------------------------
# Writing the files
# --------------------------------------------------------------------------

def save_gif(state, path, scale=16):
    count, delay, _ = ANIMATION[state]
    frames = [scene(state, index).image(scale).convert("RGB") for index in range(count)]
    # One shared palette for every frame, so colours cannot shift between frames.
    colors = sorted(set(color for frame in frames for _, color in frame.getcolors(1 << 16)))
    swatch = Image.new("P", (1, 1))
    flat = [channel for color in colors for channel in color]
    swatch.putpalette(flat + [0] * (768 - len(flat)))
    indexed = [frame.quantize(palette=swatch, dither=Image.Dither.NONE) for frame in frames]
    indexed[0].save(path, save_all=True, append_images=indexed[1:], duration=delay, loop=0,
                    disposal=1, optimize=False)
    return count, delay


def check_gif(state, path, scale=16):
    """Decode the saved GIF again and compare it, pixel for pixel, with the frames
    it was made from. Returns (frames in the file, length of one loop in ms)."""
    count, delay, _ = ANIMATION[state]
    with Image.open(path) as gif:
        if gif.info.get("loop") != 0:
            raise AssertionError("%s does not loop forever" % path)
        index = 0
        total = 0
        for number in range(gif.n_frames):
            gif.seek(number)
            shown = int(gif.info.get("duration", 0))
            if shown <= 0 or shown % delay:
                raise AssertionError("%s frame %d has an odd duration" % (path, number))
            decoded = gif.convert("RGB")
            # Identical neighbours are stored once with a longer duration.
            for _ in range(shown // delay):
                expected = scene(state, index).image(scale).convert("RGB")
                if decoded.tobytes() != expected.tobytes():
                    raise AssertionError("%s frame %d does not match the drawing" % (path, index))
                index += 1
            total += shown
        if index != count:
            raise AssertionError("%s holds %d of %d frames" % (path, index, count))
        return gif.n_frames, total


def circle_crop(image, size):
    """The small image the way Discord shows it: scaled down and cut to a circle."""
    small = image.convert("RGBA").resize((size * 4, size * 4), Image.LANCZOS)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    small.putalpha(Image.composite(small.getchannel("A"), Image.new("L", small.size, 0), mask))
    return small.resize((size, size), Image.LANCZOS)


def rounded(image, size, radius):
    small = image.convert("RGBA").resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), radius * 4, fill=255)
    small.putalpha(mask.resize((size, size), Image.LANCZOS))
    return small


def label_font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                                  # older Pillow
        return ImageFont.load_default()


def mock_card(still, badge_image, lines, large=96, small=30):
    """A rough stand-in for a Discord activity card, for judging sizes only."""
    panel = Image.new("RGBA", (372, max(large + 24, 14 + 20 * len(lines) + 10)), rgb("232428") + (255,))
    panel.alpha_composite(rounded(still, large, 8), (12, 12))
    if badge_image is not None:
        ring = Image.new("RGBA", (small + 8, small + 8), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((0, 0, small + 7, small + 7), fill=rgb("232428") + (255,))
        ring.alpha_composite(circle_crop(badge_image, small), (4, 4))
        panel.alpha_composite(ring, (12 + large - small, 12 + large - small))
    draw = ImageDraw.Draw(panel)
    y = 14
    for index, text in enumerate(lines):
        draw.text((large + 28, y), text, fill=rgb("F2F3F5") if index == 0 else rgb("B5BAC1"),
                  font=label_font(14 if index == 0 else 13))
        y += 20
    return panel


def contact_sheet(stills, badges, path):
    pad = 16
    font = label_font(15)
    width = 1500
    sheet = Image.new("RGBA", (width, 2330), rgb("15161A") + (255,))
    draw = ImageDraw.Draw(sheet)

    def title(text, y):
        draw.text((pad, y), text, fill=rgb("F2F3F5"), font=font)
        return y + 26

    y = title("Stills (1024 x 1024 files, shown at 256)", pad)
    for index, state in enumerate(STATES):
        sheet.alpha_composite(stills[state].resize((256, 256), Image.NEAREST), (pad + index * 272, y))
        draw.text((pad + index * 272, y + 260), "claude_%s" % state, fill=rgb("B5BAC1"), font=font)
    y += 296

    y = title("Large image at card sizes: 120, 80, 60 px, then the 60 px one blown up 4 times", y)
    for index, state in enumerate(STATES):
        x = pad + index * 368
        for size in (120, 80, 60):
            sheet.alpha_composite(rounded(stills[state], size, max(4, size // 10)), (x, y))
            x += size + 8
        tiny = rounded(stills[state], 60, 6)
        sheet.alpha_composite(tiny.resize((240, 240), Image.NEAREST), (pad + index * 368, y + 132))
    y += 132 + 240 + 20

    y = title("Badges (512 x 512 files, shown at 128), then cut to a circle at 30, 24, 20 px, "
              "then the 24 px one blown up 6 times", y)
    names = list(PLAN_BADGES) + list(STATE_BADGES)
    for index, name in enumerate(names):
        x = pad + index * 208
        sheet.alpha_composite(badges[name].resize((128, 128), Image.NEAREST), (x, y))
        draw.text((x, y + 132), "badge_%s" % name, fill=rgb("B5BAC1"), font=font)
        offset = x
        for size in (30, 24, 20):
            sheet.alpha_composite(circle_crop(badges[name], size), (offset, y + 160))
            offset += size + 8
        sheet.alpha_composite(circle_crop(badges[name], 24).resize((144, 144), Image.NEAREST), (x, y + 200))
    y += 200 + 144 + 20

    y = title("Rough card mock-ups (sizes only; this is not a screenshot of Discord)", y)
    cards = (
        ("working", "20x", ("Claude Code", "Max 20x · Working", "1.25B+ tokens · 300h+ all time", "12:34 elapsed")),
        ("thinking", "20x", ("Claude Code", "Max 20x · Thinking", "312.4M+ tokens · 5h+ today", "12:49 elapsed")),
        ("waiting", "5x", ("Claude Code", "Max 5x · Waiting", "1,204 messages today", "13:20 elapsed")),
        ("idle", "claude", ("Claude Code", "Idle", "2 sessions active now", "21:05 elapsed")),
    )
    for index, (state, badge_name, lines) in enumerate(cards):
        card = mock_card(stills[state], badges[badge_name], lines)
        sheet.alpha_composite(card, (pad + (index % 2) * 740, y + (index // 2) * 136))
    small_card = mock_card(stills["working"], badges["20x"], cards[0][2], large=60, small=22)
    y += 2 * 136 + 8
    sheet.alpha_composite(small_card, (pad, y))
    sheet.alpha_composite(small_card.resize((small_card.width * 3, small_card.height * 3), Image.NEAREST), (pad + 400, y))
    y += small_card.height * 3 + 20

    y = title("Animation frames (512 x 512 GIF files, each frame shown at 112)", y)
    for state in STATES:
        count, delay, _ = ANIMATION[state]
        draw.text((pad, y), "claude_%s.gif  %d frames, %d ms each" % (state, count, delay),
                  fill=rgb("B5BAC1"), font=font)
        for index in range(count):
            frame = scene(state, index).image(4).resize((112, 112), Image.NEAREST)
            sheet.alpha_composite(frame, (pad + index * 120, y + 22))
        y += 22 + 112 + 14
    sheet.crop((0, 0, width, min(sheet.height, y + pad))).convert("RGB").save(path)


def main():
    out = HERE
    stills, badges = {}, {}
    for state in STATES:
        stills[state] = scene(state, ANIMATION[state][2]).image(32)
        stills[state].convert("RGB").save(os.path.join(out, "claude_%s.png" % state))
        gif_path = os.path.join(out, "claude_%s.gif" % state)
        save_gif(state, gif_path)
        stored, loop_ms = check_gif(state, gif_path)
        sys.stdout.write("claude_%s.gif decodes back to its %d drawn frames (%d stored), one loop is %d ms\n" % (
            state, ANIMATION[state][0], stored, loop_ms))
    for name in PLAN_BADGES + STATE_BADGES:
        badges[name] = badge(name).image(16)
        badges[name].save(os.path.join(out, "badge_%s.png" % name))
    contact_sheet(stills, badges, os.path.join(out, "contact_sheet.png"))
    for name in sorted(os.listdir(out)):
        if name.endswith((".png", ".gif")):
            with Image.open(os.path.join(out, name)) as image:
                frames = getattr(image, "n_frames", 1)
                sys.stdout.write("%-22s %4d x %-4d %2d frame(s) %7d bytes\n" % (
                    name, image.width, image.height, frames, os.path.getsize(os.path.join(out, name))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
