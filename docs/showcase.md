# mediasweep in 30 seconds: Short / Reel shot list

A vertical video (YouTube Shorts, Instagram Reels, TikTok) that shows what mediasweep does and why it's
safe. Everything is recorded from the **made-up demo folder**, never your own drives.

## Format

- **9:16, 1080 × 1920, 30 fps, 30 seconds.** A 15-second cut is at the end.
- Record the app at **1440 × 860** (the size the screenshots use), then crop and zoom into a 9:16 frame
  in the editor. Each beat below says what to frame.
- **Captions burned in** (most people watch muted): large, two lines at most, in the top third so the
  platform's buttons don't cover them.
- Light theme for most shots; one beat in dark.
- Music: an upbeat, royalty-free track. Cut on the beat at each ▸.

## Before recording

```bash
.venv/bin/python demo/make_demo.py ~/mediasweep-demo
.venv/bin/mediasweep
```

- Add `~/mediasweep-demo` as a folder and tick it. Set a TMDB key, or the Movies beat has no matches.
- Settings › Photos: home area **Lisbon**, so the Sintra weekend is one event.
- Run one duplicate scan first so Home has numbers.
- Hide anything personal: other drives' names, the panel clock if it shows your location, notifications
  (GNOME: turn on Do Not Disturb).
- Screen recording: GNOME's **Ctrl+Shift+Alt+R**, or OBS with a window capture.
- `docs/demo.gif` (`demo/screenshots.py --set gif`) walks the same route and is a handy storyboard.

## Shot list

| Time | Frame (9:16 crop) | On screen | Caption | Voice-over (optional) |
|---|---|---|---|---|
| 0:00–0:03 | Home, zoomed on the drive cards and "you could free" | Cursor moves to **Tidy this drive** | **Your drives are a mess.** | "Duplicates, badly named movies, thousands of photos…" |
| 0:03–0:06 | Duplicates review, the card list | Click **Mark the extra copies**: badges flip to Trash, names strike through | **Duplicates: one click.** | "mediasweep finds every extra copy, across drives." |
| 0:06–0:08 | Similar photos card, then Quick Look | Press **Space**: the photo fills the frame, arrow to the next | **The best photo is kept.** | — |
| 0:08–0:11 | Trash confirmation dialog, zoomed on "Nothing is deleted" | Click **Move to Trash**, Done card with **Undo** | **Nothing is deleted. Ever.** | "Everything goes to the drive's own Trash, and can be undone." |
| 0:11–0:15 | Movies & TV, Matches list with posters | Scroll the titles; the 100 % match pills | **Movies & TV, named for Plex.** | "It looks every movie and episode up on TMDB…" |
| 0:15–0:18 | Before & after, the two trees | Click a file on the left: its new place lights up on the right | **See every move first.** | "…and shows exactly where each file goes." |
| 0:18–0:23 | Photos & Videos, event cards + photo grid | Click **Sintra** (12–13 Apr, 2 days); the grid fills; switch to **Map** | **Photos sorted by trip.** | "Photos become events, by time *and* place, named offline." |
| 0:23–0:26 | Home, dark theme | Toast: *Finished tidying Demo disk* | **Every change: undoable.** | "Every change is in History. Ctrl+Z to undo." |
| 0:26–0:30 | End card: app icon, name, "Free · Ubuntu · github.com/fipity/mediasweep" | — | **mediasweep** · free for Ubuntu | "mediasweep. Tidy drives, safely." |

### The 15-second cut

0:00 Home and Tidy (2 s) ▸ Mark the extra copies (3 s) ▸ "Nothing is deleted" (2 s) ▸ Movies matches (3 s)
▸ Photos events (3 s) ▸ end card (2 s).

## Description and pinned comment

> mediasweep tidies your Ubuntu drives: duplicate files, movie & TV names (Plex/Jellyfin) and photos
> sorted into trips by time and place. Nothing changes without a preview, deleted files go to the
> Trash, and every change can be undone. Free and open source: github.com/fipity/mediasweep

Suggested tags: #ubuntu #linux #opensource #plex #jellyfin #photography #declutter

## Checks before posting

- [ ] Only demo files are visible: no real names, folders, drives or places.
- [ ] No GPS from your own photos (the demo's Lisbon, Sintra and Porto are made up).
- [ ] TMDB attribution: "This product uses the TMDB API but is not endorsed or certified by TMDB."
      goes in the description if posters show.
- [ ] The map stays on the offline grid (no OpenStreetMap tiles), or credit "© OpenStreetMap
      contributors" if tiles are on.
- [ ] Captions sit clear of the platform's buttons (top third).
