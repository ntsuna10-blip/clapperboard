# voice.voxcpm2 1.1.1

GPL-3.0-only local text-to-speech adapter for the optional VoxCPM2 engine.

This plugin does not bundle the VoxCPM2 model or its Python runtime. To use it, install
the model and a Python environment that provides the voxcpm package, then set:

- LS5_VOX_PYTHON to that environment's python.exe
- LS5_VOX_MODEL to the VoxCPM2 model directory

The adapter produces one mono WAV per dialogue line at the model's native rate
(VoxCPM2: 48 kHz) and returns the rate, sample count, seed and SHA-256 in its reply.
Requests are loopback-only and are executed by the isolated plugin host. A missing
runtime or model fails closed with a clear error; it is never downloaded automatically.
