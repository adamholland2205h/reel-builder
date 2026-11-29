# Reel Builder — adamtemedia

Plug in a drive, write a brief, pick a style. Reel Builder judges your footage, picks the moments,
cuts to pauses or to the beat, reframes, adds Whisper captions and music, and builds **new timelines in
DaVinci Resolve** (graded your way) for you to check. It never touches your existing timelines.

## Install (once)
1. Double-click **Install Reel Builder.command**. If macOS blocks it, right-click › Open.
   It installs the app to ~/Applications, sets up its own Python, and downloads Whisper (~1.6 GB). It takes about 5–10 minutes.
2. **Claude Code on your Max plan:** in Terminal run `claude` once and sign in with your Max account.
   Reel Builder only ever uses that login, so there's no API key and no extra billing. (The app strips any API key it finds.)
3. **Resolve:** Preferences › System › General › *External scripting using* = **Local**. Keep a project open.

## Make an edit
1. **Footage:** pick the drive, open a folder, then press *Use this folder* (or tick single clips).
2. **Brief:** write notes in plain English, and optionally attach the client's brief (PDF/Word/text).
3. **Format and settings:** tick 9:16 / 16:9 / 1:1 / 4:5 (one timeline each). Choose the resolution per format, fps, length and how many edits.
   *Grade from timeline* = your graded timeline (e.g. "open gate"). The edit copies that grade clip by clip (DRX), so your node tree and FilmBox come across.
4. **Style:** Talk reel, Party highlight, Fitness promo, Talking-head ad, or any style you've saved or learned.
5. **Music:** choose a track. Click the waveform to set the start (it snaps to a downbeat), or leave it on auto for the strongest section. Set fade in/out and level.
6. **Build edit.** The log shows each step. When it's done, the new timelines are in Resolve under *Reel Builder › <edit name>*.

## Revise
**Edits** tab › open an edit › write notes ("tighter start, end on the crowd") › **Make new version**.
It builds `_v2` timelines next to the originals. Tick *Also save as a rule* to teach the style permanently.
You can also queue H.264 or ProRes 422 HQ renders (Rec.709 / Rec.709 Scene tags). They're only queued and won't start until you press Render All.

## Learn a style
**Learn a style** › choose someone else's finished edit. It measures cut pace, shot lengths, beat sync, captions
(Apple's on-device text recognition), framing, loudness and colour. Then one Claude call writes the rules, and it's saved as a style.

## What runs where (to keep usage low)
| Step | Where | Cost |
|---|---|---|
| Clip judging (sharpness, shake, exposure, people, Apple aesthetics, utility/floor shots) | Mac, on-device | free |
| Whisper transcription + word timings (mlx / WhisperX alignment) | Mac GPU | free |
| Beats/downbeats (Beat This!), cut points, reframing, captions, music fades | Mac | free |
| Picking talk moments | Claude Code — 1 call per job, transcript as numbered sentences | Max plan |
| Content review of footage | Claude Code — only shortlisted clips, 1 contact-sheet image each, 8 per call | Max plan |
| Learning a style | Claude Code — 1 call | Max plan |
Every analysis is cached, so re-running a job doesn't re-analyse anything.

## Your rules built in
- 25 fps timeline; 50p hero clips conformed to 25 (= 50% slow-mo) as *separate* media-pool copies.
- Party edits: busy cuts on the beat, end on dancing (never the cake), rejects boring/empty/floor shots, checks 10 frames per clip.
- Talk reels: value only, setup first, cuts in pauses, fillers removed, never mid-thought, last take wins, hook card with no captions underneath, ~120% punch-ins on alternate cuts.
- Audio: ch1 dialogue +3 dB, Voice Isolation 20 (hard capped at 28).
- Colour: DWG/Intermediate timeline → Rec.709 (Scene) output per timeline, grades copied from your hero clip (no auto balance, ever), then a scope check of a still with plain-English notes.

## Troubleshooting
- **"Resolve not reachable":** open Resolve with a project, and check that External scripting = Local. Then use *Rebuild in Resolve* on the edit.
- **"Sign in needed":** run `claude` in Terminal and sign in with your Max account (`/login`).
- **Max limit reached:** the edit plans are kept, so try again when your limit resets.
- **Repair install:** run `~/Applications/Reel Builder.app/Contents/Resources/setup.sh`.
- Logs: `~/Library/Application Support/Reel Builder/app.log` and each job's `log.txt`.
