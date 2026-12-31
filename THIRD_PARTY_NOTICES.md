# Third-party notices

Neyra source files retain their existing MIT license. Distributed builds also
include third-party software under its own licenses.

- **Piper 1.8**: GNU General Public License, version 3 or later. See
  `packaging/licenses/Piper-COPYING.txt` and the [upstream source](https://github.com/OHF-Voice/piper1-gpl).
- **ONNX Runtime**: MIT license. See `packaging/licenses/ONNXRuntime-LICENSE.txt`
  and the [upstream source](https://github.com/microsoft/onnxruntime).
- **ONNX** (used once to rewrite the Voz decoder batch): Apache License, version
  2.0. See `packaging/licenses/ONNX-LICENSE.txt` and the
  [upstream source](https://github.com/onnx/onnx).
- **LiteRT 2.3**: Apache License, version 2.0. The Python runtime is installed
  from `ai-edge-litert`; see the
  [upstream source](https://github.com/google-ai-edge/LiteRT).

The build script includes these license texts in the app's `licenses` directory.
Piper voice weights download separately on first use. The default voice is
[en_US-lessac-medium](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/lessac/medium);
its model card describes the voice's attribution and licensing. Additional
selectable voices are [British English Alan](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_GB/alan/medium)
and [Greek Rapunzelina](https://huggingface.co/rhasspy/piper-voices/tree/main/el/el_GR/rapunzelina/low).
Their model cards describe their separate voice licensing and attribution.

## Python Voz adaptation

`neyra/voz.py` adapts Desert Ant Labs source and remains subject to its
Source-Available License, not MIT. Copyright © 2026 Desert Ant
Labs B.V. See `packaging/licenses/DesertAnt-LICENSE.md` and
[the runtime notes](docs/providers-and-python-voz.md). Voz is powered by
[Desert Ant Labs](https://desertant.com).

## Cohere Transcribe

The [Cohere Transcribe 2.0 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
weights download on first use under the Apache License, version 2.0, and are not
bundled. `neyra/cohere.py` follows the audio preprocessing of the Apache-2.0
[Transformers](https://github.com/huggingface/transformers) feature extractor.
`neyra/cohere_align.py` is a NumPy port of the word timestamp alignment in the
same library's Cohere processor.

## Python meeting runtime

`neyra/align_runtime.py`, `neyra/who_runtime.py`, `neyra/clear_runtime.py`, and
`neyra/gist_runtime.py` adapt the Desert Ant Core 4.0.0 SDK at commit
`9ac125cc4b10696a7ae1d18723fb585b8c025ee1`. Their model weights download from
Hugging Face on first use and remain under the Desert Ant Labs Source-Available
License. The full license pointer is in `packaging/licenses/DesertAnt-LICENSE.md`.
Clear also retains the DeepFilterNet 3 MIT notice in its Python module.

- **Telegram TinyASR** — [checkpoints and vocabulary](https://huggingface.co/TelegramMessenger/TinyASR)
  downloaded separately under Apache-2.0. Neyra's Vulkan implementation uses
  the [TinyASR Rust implementation](https://github.com/dkaraush/tinyasr) and
  Telegram's training and export code as architecture references.
