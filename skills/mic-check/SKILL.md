---
name: mic-check
description: 'Find out why dictation or a call mishears: which microphone macOS, Wispr Flow and Audio Debugger use, the S70 wireless mic settings, and how loud and clear the last dictations were. Use when the user says "my mic isn''t doing a good job", "check my mic", "bad transcription", "why does Wispr mishear me" or "what are my mic settings".'
allowed-tools: Bash
---

# Mic check

```bash
~/.claude/skills/mic-check/mic_check.py
```

It only reads, takes a few seconds, and prints JSON. `problems` is the answer, worst first, each with a `fix`. No words of any
dictation are read or printed, and no sound is recorded: it measures the audio Wispr Flow already kept.

1. **Say the first problem and its fix** in one sentence. Nothing in `problems` means the sound is fine: look at the
   words instead (names go in Wispr Flow's Dictionary).
2. **Fix what a command can fix**, and say what it was before:
   - the S70's gain or noise reduction: `s70 optimal`. Wait a few seconds; it can go silent just after a change.
   - the wrong default mic: `~/.local/bin/mic`.
   - Wispr Flow on another mic than macOS: the user picks it in Wispr Flow's settings.
3. **Prove it.** Ask for one more dictation, run the check again, and compare `dictations.recent[0]` with the ones before.
4. **To see and hear it,** open Audio Debugger (`open -a "Audio Debugger"`) and have the user press **W**: the last 9
   dictations, with waveforms, scores and what was heard.

## Reading the numbers

- `speech_db`: how loud the voice is. Under −38 is too quiet.
- `gap_db`: how far the voice stands above the room. Under 15 is hard to understand; 25 and more is good.
- `clipped_pct`: over 0.1 means too loud. `silent_pct`: noise reduction cuts to pure silence between words, so some is
  normal with it on.
- `by_mic` compares every mic whose dictations Wispr Flow still has sound for, about the last two weeks.
- `track_mode: stereo` on the S70 with one transmitter may put the voice in one channel only, which loses about 6 dB
  when an app mixes to mono. `s70` can't change it; the phone app can. Not confirmed on the device.
