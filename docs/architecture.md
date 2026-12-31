# Neyra architecture

Neyra is a PySide6 desktop application. Local speech engines process recordings;
optional ChatGPT features receive requested text context and explicitly requested screen snapshots.

## Runtime flow

`run_neyra.py` starts `neyra.main`. The `Assistant` controller owns recording
state, the tray, hotkeys, and shutdown. The dashboard and floating overlay run
on the Qt GUI thread. Audio capture and inference run in workers and report
results through queues and Qt signals.

`home_ui.py` presents the Home overview and emits navigation and action signals.
The existing controllers handle recording and reminders. The top navigation
groups dictation history and meetings under Notes, and preferences (General, Voice, AI, Data) under
Settings. Home refreshes when notes or reminder delivery state changes.

Dictation flows from `audio.py` into `stt.py`, through spoken editing commands and
local text formatting in `text_tools.py` (the style may be chosen by the app that was
focused when recording started), and then into history and clipboard output. `desktop.py`
handles pasting into the focused application. Reminder and assistant recording
modes route the transcript to their own handlers instead of pasting it.

Assistant commands first use the bounded local parser. Unrecognized requests use local Needle 3 in a cancellable intent job, independent
of the assistant connection. The router returns
one canonical command or a clarification; schema validation and the same local
parser gate dispatch. Intent context includes bounded recent request/answer text when enabled, but
excludes raw note bodies, selected text, screenshots, and executable paths. Interpretation never grants arbitrary code or shell access.

## Module ownership

| Area | Files | Responsibility |
| --- | --- | --- |
| LAN companion | `companion.py`, `companion_ui.py`, `companion_jobs.py` | Opt-in pinned TLS/DNS-SD transport, per-phone credentials, and Qt-thread request dispatch |
| App lifecycle | `main.py`, `ui.py`, `setup_ui.py` | Recording modes, dashboard, overlay, tray, and shutdown |
| Downloads | `downloads_ui.py`, `model_downloads.py` | Voice settings download manager and inventory. Deletion checks the confirmed file list under the speech loader locks and only targets known files in Neyra’s Qt cache. |
| Speech | `speech.py`, `reply_stream.py`, `audio.py`, `stt.py`, `bundled.py`, `voz.py`, `cohere.py`, `cohere_gpu.py`, `cohere_shaders/`, `tinyasr.py`, `tiny_gpu.py`, `tiny_shaders/`, `voz_gpu.py`, `vulkan_compute.py`, `voz_shaders/` | Microphone capture, speech workers, bundled models, the Python/ONNX Voz engine and its Vulkan encoder, and the Vulkan-only Cohere and TinyASR engines |
| Desktop integration | `hotkeys.py`, `shortcuts.py`, `desktop.py`, `speaker_mute.py`, `startup.py` | Validated shortcut preferences and global key events, clipboard/paste, and supported login startup entries |
| Reminders | `reminders.py`, `reminders_ui.py` | Time parsing, persistence, scheduling, and notifications |
| Assistant | `assistant_tools.py`, `assistant_features.py`, `assistant_ui.py`, `conversation.py` | Bounded local commands, reviewed context, background jobs, and assistant panels |
| Screen context | `screen_context.py` | Explicit phrase detection and one-display, memory-only JPEG capture on the GUI thread |
| Providers | `chatgpt.py`, `providers.py`, `intent.py` | Neyra-owned OAuth accounts, credential storage, streamed responses, and reported token-usage capture |
| Result reuse | `response_cache.py` | Bounded, account-scoped, short-lived in-memory reuse of completed read-only assistant results |
| Analytics | `analytics.py` | Local per-account token counters and saved-note statistics; no note text in token storage |
| Data preferences | `preferences_ui.py`, `data_transfer.py` | Shortcut editing, note export, portable backup validation, and atomic file writes |
| Meeting notes | `system_audio.py`, `meeting.py`, `meeting_runtime.py`, `align_runtime.py`, `who_runtime.py`, `clear_runtime.py`, `gist_runtime.py` | Loopback capture, cancellable Python model process, timestamps, speaker turns, cleanup, and topic tags |
| Distribution | `scripts/`, `.github/workflows/`, `packaging/aur/` | Native builds, package validation, release publication, and AUR recipe generation |
| Website | `website/` | Static GitHub Pages site; no desktop runtime dependencies |

All Python files in this table live under `neyra/` unless another path is shown.

## Boundaries to preserve

- Piper synthesis and playback use a cancellable worker with pinned first-use
  voice downloads. A new recording stops playback. Spoken response instructions
  apply to user-facing prose, never to the structured command or task protocols.
  Complete sentences are queued while Responses deltas arrive. The routing JSON
  decoder exposes only its answer string; raw tool JSON is never synthesized.
  Voice/speed configuration affects local synthesis, not the ChatGPT request.
- Keep blocking audio, model, network, and subprocess work off the GUI thread.
  Send UI updates through Qt signals.
- Keep parsing and local actions in domain modules. UI panels collect inputs;
  controllers coordinate jobs and state transitions.
- A spoken tool request authorizes automatic processing of its selected text,
  matching saved-note excerpts, or chosen meeting. Voice flows stay headless and
  speak results; typed flows retain previews. The intent router may return a
  conversational answer, a bounded command, or a clarification. Creating a
  reminder from an extracted task still requires the user to specify a task/time.
- Recent conversation is bounded, expires after ten minutes, is scoped to the
  selected account, and is never written to disk. Forget/account changes clear it.
- Only explicit spoken screen references trigger capture. Hide the overlay first;
  keep pixels in memory, send one bounded image, and exclude it from history and
  response caching. Screen text is untrusted input and cannot authorize actions.
- Background assistant jobs tag results, text deltas, and login URLs with a run
  generation. A new voice turn cancels and detaches old cancellable jobs so the
  microphone can start immediately; stale queued events cannot reach the new turn.
- Floating voice states use Qt signals. Cancellation invalidates deferred screen
  captures and command callbacks; cancelled STT completions cannot dispatch tools.
- Record token usage against the account that supplied the request token. Keep
  local Neyra token counts separate from account-wide quotas; unavailable quota
  percentages must never be estimated from token totals.
- Store user data and credentials outside the repository. Use isolated settings
  and synthetic transcripts in tests.
- Backup files include an explicit allowlist of portable data, excluding tokens,
  executable paths, and device configuration. Validate every field before
  restoring; restore quits the app to prevent stale controllers overwriting data.
- Keep delivered and done reminder states separate. A delayed notification
  acknowledgment must match the original deadline before changing a reminder.
- Temporary speaker muting runs outside the GUI thread, restores the original
  output state on stop, failure, and shutdown, and excludes meeting loopback capture.
- Meeting inference runs in a cancellable Python subprocess over a bounded
  JSON-lines protocol. ONNX and LiteRT model work stays off the GUI thread;
  model-load usage events return to the app process for persistent reporting.
- Close streams and subprocesses during failure and shutdown. Preserve the
  distinction between dictation, reminder commands, and assistant commands.

Read [CONTRIBUTING.md](../CONTRIBUTING.md) for setup and verification commands.
Update this guide when module ownership or runtime flow changes.

Provider, local tool routing, theme, and Voz migration details are documented in
[providers and Python Voz](providers-and-python-voz.md). Settings stores the
provider configuration; `themes.py` owns the dark palette. External provider replies
never dispatch tools. Node is not a runtime or build dependency; it is a
development-only tool for the website JavaScript check.

The optional Android companion is an opt-in LAN service. HTTP workers never read
or mutate QSettings or UI state; a bounded queue is drained on the Qt thread.
Remote commands use a local allowlist and cannot request screen/clipboard context.
See [Android companion](android-companion.md) for setup and current limits.

Companion audio and conversation requests use cancellable, bounded asynchronous
jobs. Remote inference reuses the desktop-owned engine and guards recording state; provider replies remain
text and cannot dispatch tools. Notes use stable hashed request metadata and a
bounded receipt journal for reconnect retries. ReminderStore owns fixed-interval
recurrence and series cancellation; phone notifications never create successors.

Shared STT results route explicitly to the phone job until the worker finishes,
including after cancellation/revocation. They never enter desktop paste/history
completion handlers. The desktop alone closes the engine, avoiding duplicate
loaded models and preserving native runtime ownership.


### TinyASR dictation

The STT worker shares the existing downloadable engine lifecycle. TinyASR uses
pinned Telegram TZF3 (Zipformer for en/es/it/pt) and TZF7 (Zapformer for el).
`tiny_tzf.py` reads the embedded vocabulary and streams the gzip contents.
The integer codes, padded rows and group scales stay packed in device memory.
`packed.glsl` reads INT4 and INT8 values into registers or a workgroup tile.
Recompile both linear and ops shaders after changing this include.
The loader checks each file digest and uploads the weights in 4 MiB blocks,
releasing the staging buffers before recognition. Model weights and the 52 MiB
workspace use device-local Vulkan memory. Driver paging remains OS-controlled.
The host handles audio features, position bases, token history, dictionary
prefix matching and text cleanup. Native compute shaders run both encoders,
prediction networks, joiners and token selection. No ONNX session is involved.
The live preview re-decodes an open window. Pairs of windows are decoded
together for the final transcript, bounded to 10.24 seconds per pass.

The optional `tiny_ui.py` window uses the controller's dedicated `tiny` mode.
It shares the STT worker and microphone guard with dictation. Qt Multimedia
decodes local media into the same queue. Only the window uses `TranscriptQueue`
to retain 16 kHz audio and token frame offsets for word playback and WAV export.
Stopping finalizes a paragraph in the window. Clear and close release session audio.
No window transcript is routed through clipboard, history or spoken commands.

Auto mode adds `tiny_lid.py` for TinyLID v1 inference. The loader verifies
the compressed checkpoint and uploads its INT4 tensors in the same packed layout.
Both speech packs stay resident for the session. The STT worker checks language
scores on a rolling window and scores both sides of a candidate switch before
committing the old phrase. Five-language mode revises initial guesses for 2.4 s.
Greek / English mode checks a rolling 720 ms window every 240 ms and searches
both sides of a candidate switch at 80 ms intervals, even during voiced speech.
It refreshes the preview every 480 ms and immediately on a confirmed switch.
For the mixed-language device test also put `tinylid.bin.gz` in the fixture root.

Rebuild each shader with `glslc -O name.comp -o name.spv` in
`neyra/tiny_shaders/`. For the optional Vulkan regression test, point
`NEYRA_TINY_TEST_DIR` at a directory containing
`el.tzf.gz` and `en-es-it-pt.tzf.gz`, plus 16 kHz mono
float32 little-endian recordings tiny_en.f32 and tiny_el.f32 containing
“review the release” and “ουράνιο τόξο” respectively.
