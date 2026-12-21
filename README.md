<!-- Release 1.1.0 · integration 1.1.0 · engine add-on 3.11.0 -->
# voicebm-ha — the VoiceBM integration for Home Assistant

**A Home Assistant integration that adds speaker identity to your voice
pipeline — who is speaking, on the same audio your existing Whisper already
transcribes.** It installs via HACS and is backed by an engine add-on that runs
the voice biometrics.

> **Built on [VoiceBM](https://github.com/cybericebyte/VoiceBM) by
> [@cybericebyte](https://github.com/cybericebyte).** All of the voice-biometrics
> engine — speaker embeddings, gallery matching, enrollment, the whole identity
> core — is @cybericebyte's original work, released under the MIT License
> (© 2025 cybericebyte). This project does **not** claim that work. It is a
> standalone Home Assistant packaging of it, so VoiceBM installs cleanly via HACS
> and runs as a first-class part of a Home Assistant voice pipeline. Both
> copyright notices are retained in [`LICENSE`](LICENSE), as MIT requires. Please
> star and support the [original project](https://github.com/cybericebyte/VoiceBM).

See [`DIRECTION.md`](DIRECTION.md) for why this repo is integration-first and
where it's headed.

## The integration, and the engine behind it

The product is the **integration**. It's what you install, configure, and see:

- **`custom_components/voicebm/`** — the **HA integration** (HACS-installable).
  It registers as a Speech-to-text engine that transcribes through your existing
  Whisper and adds speaker identity on the same audio, and it provides a native
  **VoiceBM Speakers** sidebar panel (rename / merge / delete / enroll), served
  through Home Assistant so it works over HTTPS with no separate port.

Behind it runs one dependency:

- **`voicebm-engine-addon/`** — the **engine add-on**. It runs the original
  VoiceBM biometrics; it lives in its own container because the ML needs a glibc
  ONNX runtime, which can't run inside HA Core's Alpine environment. The
  integration installs it once you confirm, then configures and starts it for you
  (the same companion pattern Z-Wave JS and Matter use).

The two communicate over MQTT + a shared `/share/voicebm` folder. Transcription
never depends on identity: if the engine is down you still get Whisper's
transcript, so adding VoiceBM as your STT engine can't break your voice pipeline.

## Install

### 1. The integration (HACS)
1. HACS → Integrations → ⋮ → **Custom repositories** → add
   `https://github.com/sam3gp8/voicebm-ha`, category **Integration**.
2. Install **VoiceBM (Whisper + Speaker Identity)** → **restart Home Assistant**.

(Or copy `custom_components/voicebm/` into `config/custom_components/` manually.)

### 2. The engine app
The engine is a Home Assistant app (apps were formerly called add-ons). VoiceBM
offers to install it when you add the integration in step 3. If you agree, it
adds this repository to your app store, then installs, configures and starts
**VoiceBM engine**. The first install builds the image on your device, so it
needs internet and takes a few minutes.

If you skipped it, or an install failed, open Settings → System → **Repairs** and
choose *The VoiceBM engine is not installed*.

> **By hand instead:** either add `https://github.com/sam3gp8/voicebm-ha` as a
> repository in the app store and install **VoiceBM engine** from there, or copy
> **`voicebm-engine-addon/`** to your HAOS box so `/addons/voicebm/config.yaml`
> exists, check for updates in the app store, and install it from the local apps.
> The integration finds the engine either way.

### 3. Wire it up
1. Settings → Devices & Services → **Add Integration** → **VoiceBM** (auto-picks
   your Whisper if it's the only other STT engine). Leave *Install the engine now*
   on, unless you already have the engine.
2. Settings → Voice assistants → your pipeline → **Speech-to-text** →
   **VoiceBM (Whisper + Identity)**.
3. Speak a couple of commands, then open **VoiceBM Speakers** in the sidebar →
   *Pending voices* → name yourself. Done.

Full setup, GPU notes, and the JARVIS / Ollama integration are documented in
`voicebm-engine-addon/DOCS.md` and `custom_components/voicebm/` READMEs.

## Prerequisites
- MQTT configured in Home Assistant.
- A working Whisper add-on (VoiceBM transcribes *through* it — it isn't replaced).
- Home Assistant OS or Supervised (the engine add-on needs the Supervisor).

## Credit & license

Original VoiceBM: **[@cybericebyte](https://github.com/cybericebyte)** —
<https://github.com/cybericebyte/VoiceBM>. Licensed MIT (© 2025 cybericebyte);
see [`LICENSE`](LICENSE), retained from upstream. This fork's added HA
integration and add-on packaging are provided under the same MIT terms.
