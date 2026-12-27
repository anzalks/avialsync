# Example `VideoAnalyzerPlugin` (`avialsync-plugin-particle-tracker`)

Minimal third-party `src/`-layout template demonstrating AvialSync Plugin API v2's
active `VideoAnalyzerPlugin` seam (`PyAVReader.iter_frames`, `combined_arena_mask`,
declarative `Setting` controls, CVD-safe `OverlayLayerSpec` / `PluginFrameOverlay`
primitives, and `write_dlc_2d_csv` export).

> **Note:** The full zero-AI **Classical Particle & Arena Tracker** (multi-species
> segmentation, Kalman/CTRV/IMM/Particle state-space smoothers, tethered-animal
> de-cabling, and multi-camera 3D triangulation) ships built-in with AvialSync at
> `avialsync.analyzers.particle_tracker:ClassicalParticleTrackerPlugin`.

## Install in editable mode for plugin development

```bash
pip install -e examples/plugins/avialsync-plugin-particle-tracker
avialsync plugin-check
```
