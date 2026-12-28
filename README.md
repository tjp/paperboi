# paperboi

Photos in 64 shades on a **PicPak**, the small 4-color e-paper photo frame (4.2", 400 × 300).

<img src="frame.jpg" width="480" alt="A PicPak showing a photo of an orange rose, drawn by this program">

*A photo of the frame itself, in sunlight. Nothing on it is retouched.*

The frame's own software uses its four inks as they are: black, white, yellow and red. This program adds short extra
pulses after the normal refresh. They move single dots part of the way toward black or white, which gives greys, olives,
browns, oranges and dark reds: 64 shades in all. A dither search then places the 120,000 dots.

![The same painting on the same frame: left as the frame's own app draws it, right with this program](before_after.jpg)

*The same picture on the same frame, photographed in the same light: left sent from the frame's own app, right drawn
with this program. Both photos were straightened and white-balanced on the frame's white border; nothing else was changed.
Painting: Vincent van Gogh, L'Arlésienne (1888–89), The Metropolitan Museum of Art, public domain.*

![The face, larger](before_after_face.jpg)

**Nothing is installed.** The program runs from the frame's memory, draws one picture and is gone. It has no code that
could write the frame's storage, so your pictures, settings and the original software stay as they are.

## Try it

You need a PicPak, a USB cable that carries data, and a Mac with Python 3.10 or newer and a C compiler (`cc`). Linux should
work too, but nobody has tried it yet.

```bash
python3 -m venv .venv
```
```bash
.venv/bin/pip install -r requirements.txt
```

**1. Find out which kind of frame you have.** Plug in the frame, run this, and follow the instructions:

```bash
.venv/bin/python picpak.py card
```

The card shows the same face and gradients twice. One half looks right and the other clearly wrong. The program asks which
one is right, A or B, remembers it, and draws an example photo. You only need to do this once.

![Photos of the card on a kind A frame (left) and on a kind B frame (right)](card.png)

*Photos of the card on two frames, in room light: kind A on the left, kind B on the right. On each, the wrong half
is clearly off.*

**2. Draw a photo of your own:**

```bash
.venv/bin/python picpak.py show photo.jpg
```

Preparing takes about 10 seconds, drawing about 30. To see the result on the computer first, use `preview` in place of
`show`. You can drag the photo into the terminal window to fill in its name. The picture stays until the frame's button is
pressed, which restarts the original software.

## More photos

![Seven photos, each next to simulations of the frame showing it in 4 inks and in 64 shades](examples.jpg)

*Left the photo, middle the frame's 4 plain inks, right 64 shades. The middle and right are simulations of a kind A frame,
not photos of one: they are computed from the measured shades, at the brightness of the real photos above. Both were made
by this program, in the middle held to the 4 inks, so the only difference is the extra shades (the frame's own app places its
dots differently). The last row shows the limits: there is no blue or green ink, so a blue sky turns grey. The photos were
cropped to the frame's shape and not changed otherwise.*

*From the top:
[woman in a red headscarf](https://images.unsplash.com/photo-1782289819142-a4232301521a) (Unsplash, under its license),
[riveter at Vultee-Nashville, 1943](https://commons.wikimedia.org/wiki/File:Rosie_the_Riveter_%28Vultee%29.jpg) (Alfred T. Palmer, Library of Congress),
[Irma Lee McElroy painting an airplane wing](https://www.loc.gov/item/2017878261/) (Howard R. Hollem, Library of Congress),
[Main Reading Room of the Library of Congress](https://commons.wikimedia.org/wiki/File:LOC_Main_Reading_Room_Highsmith.jpg) (Carol M. Highsmith),
[red fox on Kodiak](https://commons.wikimedia.org/wiki/File:Red_Fox_%2828735336466%29.jpg) (Josh Blouin, U.S. Fish and Wildlife Service),
[Fuji apples](https://commons.wikimedia.org/wiki/File:Fuji_apple.jpg) (Scott Bauer, USDA Agricultural Research Service),
[sunset from Bright Angel Trail](https://commons.wikimedia.org/wiki/File:Grand_Canyon_National_Park,_Sunset_From_Bright_Angel_Trail_3379_-_Flickr_-_Grand_Canyon_NPS.jpg) (Grand Canyon National Park).
All but the first are in the public domain.*

Closer, so that every dot shows:

![Parts of four of the photos, enlarged](zoom.jpg)

## Status

This is a prototype. It has drawn on three frames: two of kind A and one of kind B. On one of them (kind A) that was with
the original software (V0.4.1) in place, and the frame's button went back to its own pictures afterwards. If neither half
of the card looks right on yours, please open an issue with a photo.

The colors shift a little with the frame's temperature. Both kinds were measured on a flatbed scanner, which is a few
degrees warmer than a desk.

## How it works

| file | what it does |
|---|---|
| `picpak.py` | the commands; loads the program and the picture into the frame |
| `encode.py` | photo → dots: fits the photo to the panel's range, decides which shades each dot may take, runs the search |
| `search.c` | the search: tries changes dot by dot and keeps those that look closer to the photo through a model of the eye |
| `frames/A.npz`, `B.npz` | what the 64 shades look like on each kind of frame, and how dots shift beside each other |
| `firmware/` | the program that draws (`main/oneshot.c`), built as `oneshot.img`, and the 20 pulse tables of each kind (`pulses_A.bin`, `pulses_B.bin`) |

Every pulse toward one side is paired with one toward the other. On kind A the two are equal, so no dot is left with a net
charge; on kind B they cancel to within one frame (8 ms) of full drive.

The white ink of kind B darkens faster: with kind A's pulses, its first steps from white are so large that light greys turn
grainy. So kind B gets gentler pulses, the first two steps of them at about half the voltage.

Before anything is loaded, `picpak.py` checks that the chip is the PicPak's and that the PicPak's own software is on it, and
asks if it is not. The loaded program then checks the panel's ID and draws nothing on a panel it does not know.

## Credits and license

**The extra pulses rest on the [E-paper LUT research](https://github.com/jonasniesner/epaper-lut-research) by Jonas Niesner.**
He worked out and published how the pulse tables of this family of panels are built, how to load one without changing
anything permanently, how to keep them safe for the panel, and that further short passes after a refresh give extra
colors. We wrote our own table builder from his documentation (CC BY 4.0) and measured our own pulses; none of his tables
or code is included. He credits [Nic Limper](https://github.com/nlimper) for part of it, including the finding that a table
which ends on a voltage keeps driving the dots, which is why ours all end at zero volts.

- The dot search is Direct Binary Search, by Mostafa Analoui and Jan Allebach (1992).
- `firmware/oneshot.img` contains parts of Espressif's ESP-IDF (Apache 2.0).
- The face on the card is from [Unsplash](https://images.unsplash.com/photo-1595887543484-e4a94a97abf1), under its license.
- The photos in `examples.jpg` and `zoom.jpg` are not ours; their sources are listed under them.

Everything else here, `example.png` included, is MIT: see [LICENSE](LICENSE). "PicPak" names the device this works with;
there is no affiliation.
