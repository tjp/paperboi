#!/usr/bin/env python3
"""Show a photo on a PicPak in 64 shades instead of 4 inks. Nothing is installed on the frame.

    python picpak.py card            START HERE: draw the test card and say which half looks right
    python picpak.py show PHOTO      draw a photo
    python picpak.py preview PHOTO   make a picture of the result on the computer, no frame needed
    python picpak.py check           see whether the frame answers, draw nothing

The program is loaded into the frame's memory over USB and is gone when the frame restarts. It has no
code to write the frame's storage. After the draw the frame sleeps and keeps the picture until its
button is pressed."""
import argparse
import hashlib
import os
import shlex
import struct
import sys
import time
import zlib

import numpy as np

import encode

HERE = os.path.dirname(os.path.abspath(__file__))
KIND_FILE = os.path.join(HERE, "kind.txt")      # the answer to the card: A or B
USB_ID = (0x303A, 0x1001)                       # how the frame's chip (ESP32-C3) shows up on USB
SOFTWARE_AT = (0x50000, 0x1D0000)                # the two places in storage for the frame's own software
DOTS = 400 * 300

# Where the built program keeps its job (job_t in firmware/main/oneshot.c):
# the magic, 4 bytes of flags, room for the pulse tables, the dots.
MAGIC = b"PAPERBOI-1SHOT\x01\x00"
PULSE_ROOM = 12000


# ---- the picture and the program

def dots_of(shades):
    """(300, 400) shade numbers (see encode.py) -> one byte per dot, bottom row first.

    The byte is change << 6 | ink << 4 | level. `ink` says whose pulses the dot gets: 1 white,
    2 yellow, 3 red. The dot starts as ink XOR change: dark red starts red but gets yellow's pulses."""
    white, yellow, red, dark_red = 1 << 4, 2 << 4, 3 << 4, 1 << 6 | 2 << 4
    ladder, level = shades >> 4, shades & 15
    dots = np.choose(ladder, [white, red, yellow, dark_red]) | level
    dots = np.where(shades == 48, red, dots)    # dark red 0 is plain red
    return dots.astype(np.uint8)[::-1].tobytes()


def read(*path):
    with open(os.path.join(HERE, *path), "rb") as f:
        return f.read()


def program(dots, kind="A", draw=True):
    """The built program with the dots and the kind's pulses filled in."""
    image = bytearray(read("firmware", "oneshot.img"))
    pulses = read("firmware", f"pulses_{kind}.bin")
    assert image.count(MAGIC) == 1 and len(pulses) <= PULSE_ROOM and len(dots) == DOTS
    at = image.find(MAGIC) + len(MAGIC)
    image[at:at + 4] = bytes([draw, draw, 0, 0])            # draw, sleep afterwards, 2 unused
    at += 4
    image[at:at + len(pulses)] = pulses
    at += PULSE_ROOM
    image[at:at + DOTS] = dots
    return sign(image)


def sign(image):
    """Renew the checksum and the SHA-256 at the end of an ESP32 program image."""
    at, checksum = 24, 0xEF                                 # 24 bytes of header, then the segments
    for _ in range(image[1]):
        size = struct.unpack_from("<I", image, at + 4)[0]   # each: address, size, data
        checksum ^= int(np.bitwise_xor.reduce(np.frombuffer(image, np.uint8, size, at + 8)))
        at += 8 + size
    end = at | 15
    assert len(image) == end + 33
    image[end] = checksum
    image[end + 1:] = hashlib.sha256(image[:end + 1]).digest()
    return bytes(image)


# ---- the frame

def beep():
    """A sound when the frame's button is needed (macOS; elsewhere the terminal bell above)."""
    import subprocess
    try:
        subprocess.Popen(["afplay", "-v", "6", "/System/Library/Sounds/Ping.aiff"], stderr=subprocess.DEVNULL)
    except OSError:
        pass


def find(port=None):
    """Wait for the frame: it sleeps after every picture, and is on USB only while awake."""
    from serial.tools import list_ports

    def look():
        return [p.device for p in list_ports.comports()
                if (p.vid, p.pid) == USB_ID and port in (None, p.device)]

    start, reminders, found = time.time(), 0, look()
    while not found and time.time() - start < 180:
        if time.time() - start >= 20 * reminders:
            print(">>> Still waiting: press the frame's button." if reminders
                  else "\a\n>>> PRESS THE FRAME'S BUTTON NOW <<<", flush=True)
            beep()
            reminders += 1
        time.sleep(0.1)
        found = look()
    if not found:
        sys.exit("No frame appeared. Is it plugged in, with a cable that carries data and not only "
                 "power? Then run the same command again.")
    if len(found) > 1:
        sys.exit(f"{len(found)} devices like a PicPak are on USB. Unplug the others, or name one "
                 f"with --port: {' '.join(found)}")
    return found[0]


def make_sure(esp):
    """Stop if this is not a PicPak. Many small boards look the same on USB, and our program would
    drive their pins as if a panel were there. So read the name of the software in storage first."""
    if esp.CHIP_NAME != "ESP32-C3":
        esp.hard_reset()
        sys.exit(f"This is an {esp.CHIP_NAME}, not a PicPak. It was restarted, nothing was changed.")
    esp.flash_spi_attach(0)                                 # lets the loader read the storage
    names = [esp.read_flash(at + 0x50, 32).split(b"\0")[0] for at in SOFTWARE_AT]
    if b"PicPak" in names:
        return
    print("\nThis does not look like a PicPak: the PicPak's own software is not on it.\n"
          "On another device this program could drive the wrong pins.")
    if input("Type yes if you are sure that it is a PicPak: ").strip().lower() != "yes":
        esp.hard_reset()
        sys.exit("Stopped. The device was restarted, nothing was changed.")


def run(dots, port=None, kind="A", draw=True):
    """Load the program into the frame, start it, and follow it to the end."""
    from esptool import cmds
    esp = cmds.detect_chip(find(port))                      # restarts the chip into its loader
    make_sure(esp)
    cmds.load_ram(esp, program(dots, kind, draw))
    if draw:
        print("Drawing. This takes about 30 seconds.", flush=True)

    log = []                                                # what the program says, for a bug report
    for line in lines_from(esp._port):
        log.append(line)
        if line.startswith("pass"):
            print(f"\r  {line.split(':')[0]} ", end="", flush=True)
        if line.startswith(("DONE", "STOP")):
            break
    print()
    done = bool(log) and log[-1].startswith("DONE")
    if not (done and draw):
        esp.hard_reset()                                    # back to the frame's own software
    if not done:
        sys.exit("It did not finish. The frame's own software was restarted. The frame said:\n  "
                 + "\n  ".join(log or ["(nothing)"]))
    return log


def lines_from(serial, patience=60):
    """The program's own lines (they start with 1SHOT), until it is silent for `patience` seconds."""
    serial.timeout = 0.2
    buffer, last = b"", time.time()
    while time.time() - last < patience:
        try:
            new = serial.read(serial.in_waiting or 1)
        except OSError:
            sys.exit("The frame left USB before it said it was done.")
        if new:
            buffer, last = buffer + new, time.time()
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            if line.startswith(b"1SHOT "):
                yield line[6:].decode("utf8", "replace").strip()


# ---- the commands

def card(port):
    """Draw the card, ask which half is right, remember it, draw the example photo.

    Both halves of the card were made for kind A's pulses, so it is always drawn with those."""
    run(zlib.decompress(read("card.bin")), port)
    print("\nLook at the card from about an arm's length. "
          "One face looks natural, the other is clearly off.")
    kind = None
    while kind not in ("A", "B", ""):
        kind = input("Which one looks right, A (left) or B (right)? "
                     "Press Enter alone if neither does: ").strip().upper()
    if not kind:
        sys.exit("Then your frame may be a kind we have not measured yet. "
                 "Please open an issue with a photo of the card.")
    with open(KIND_FILE, "w") as f:
        f.write(kind + "\n")
    print(f"\nYour frame is kind {kind}. That is saved, you will not need it again.")
    print("\nNow a real photo:")
    show(os.path.join(HERE, "example.png"), kind, port)
    print(f"""
To draw one of your own photos:
  1. Type this, with a space at the end:   {this_command()} show
  2. Drag a photo from its folder into this window. That fills in its name. Press Enter.
  3. Press the frame's button when the program asks for it.

The photo is cropped to 4:3 around its middle. To see it on the computer first, type `preview`
instead of `show`. The frame's button brings its own pictures back.""")


def this_command():
    """How to start this program from the folder the person is in."""
    python = os.path.relpath(sys.executable)
    return shlex.join([sys.executable if python.startswith("..") else python, sys.argv[0]])


def shades_of(path, kind):
    print(f"Preparing {os.path.basename(path)} for a kind {kind} frame (about 10 seconds) ...", flush=True)
    return encode.encode(encode.load(path), kind)


def show(path, kind, port):
    run(dots_of(shades_of(path, kind)), port, kind)
    print("Done. The picture stays until the frame's button is pressed.")


def preview(path, kind):
    out = os.path.splitext(os.path.basename(path))[0] + ".preview.png"
    encode.preview(shades_of(path, kind), kind).save(out)
    print("Saved", out)


def check(port):
    print("The frame answers:", run(bytes(DOTS), port, draw=False)[0])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["card", "show", "preview", "check"])
    p.add_argument("photo", nargs="?")
    p.add_argument("--kind", choices=["A", "B"], help="only needed to override the answer to the card")
    p.add_argument("--port", help="only needed when more than one frame is plugged in")
    a = p.parse_args()

    if a.command == "card":
        return card(a.port)
    if a.command == "check":
        return check(a.port)
    if not a.photo:
        sys.exit(f"Which photo? Type `{a.command}`, a space, and drag the photo into this window.")
    if not os.path.exists(a.photo):
        sys.exit(f"No such file: {a.photo}")
    if not a.kind and os.path.exists(KIND_FILE):
        with open(KIND_FILE) as f:
            a.kind = f.read().strip()
    if a.kind not in ("A", "B"):
        sys.exit("Run `card` first: it finds out which kind of frame you have.")
    if a.command == "show":
        show(a.photo, a.kind, a.port)
    else:
        preview(a.photo, a.kind)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
