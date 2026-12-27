# Classical Particle & Arena Tracker (`avialsync-plugin-particle-tracker`)

Zero-AI (pure `numpy` + `scipy` on `PyAVReader` video streams, zero OpenCV, zero deep learning) animal, particle, and tethered-headstage video analyzer plugin for **AvialSync** (Plugin API v2).

## Capabilities

1. **Segmentation & Feature Pipeline (`segmentation.py`)**
   - Temporal percentile background (`q=10/50/90` so freezing animals never burn into the background), foreground-masked running EMA background, and Beer–Lambert flat-field optical density (`-log((I + eps)/(B + eps))`).
   - Signed-polarity glint rejection (Morris water maze), 12/14/16-bit local spatial texture variance (`Var_W(I)`) + `R - G` chrominance for low-contrast albino rodents on light bedding, vectorized Otsu, pixel-MAD, `O(1)` local adaptive, and dual-threshold hysteresis (`scipy.ndimage.binary_propagation`).
   - Tight-slice (`scipy.ndimage.label` + `find_objects`) intensity-weighted sub-pixel centroids, equivalent ellipses, 4-cue 2-state Viterbi head–tail (`±π`) disambiguation, morphological snout/tail-base extraction, and semicircular arc-stepping midline/tail skeletonization.

2. **State-Space Tracking Engine (`state_space.py`)**
   - VFR-exact linear Kalman Filter (CV / CA) with offline Rauch–Tung–Striebel (RTS) smoothing.
   - Constant Turn-Rate & Velocity (CTRV unicycle) Extended Kalman Filter.
   - 3-mode Interacting Multiple Model (IMM) filter (*Freezing/Hovering*, *Cruising*, *Ballistic Bout/Dart*) emitting continuous `freezing_prob` and `bout_prob` traces.
   - Vectorized Sequential Monte Carlo (SMC / Bayesian Particle Filter) for non-Gaussian clutter, water ripples, and cable crossings.
   - Multi-animal Hungarian linker (`scipy.optimize.linear_sum_assignment`) with Mahalanobis gating and 2D EM Gaussian Mixture Model (GMM) / EDT-watershed merged-blob splitting, feeding directly into AvialSync **Edit → Fix Tracker** (`_avialfix.csv`) and **Edit → Fix Identities…** (`_avialswap.csv`).
   - Multi-camera 3D zero-AI tracking via epipolar matching + `avialsync.core.calibration.triangulate` + 3D Kalman RTS smoothing.

3. **Tethered / Wired Animal De-Cabling (`de_cabling.py`)**
   - **(i)** Scale-selective morphological opening (`r_wire < r_kernel < r_body`) erasing ephys, Neuropixels, miniscope coax, and optogenetic fibers before moment computation.
   - **(ii)** Euclidean Distance-Transform (`distance_transform_edt`) ridge-peak torso weighting immune to doubled-over cable slack loops.
   - **(iii)** Dual-LED opponent-chrominance (`2R-G-B` vs `2B-R-G`) / IR-retroreflective headstage rigid-body beacon tracker (`0..360°` azimuth + 3-beacon 6-DOF 3D head pose).
   - **(iv)** Kalman Mahalanobis elliptical gating + overhead commutator anchor (`P_comm`) tether-ray clutter suppression.

4. **Species & Arena Presets (`species_presets.py`)**
   - `flies_walking`, `flies_tethered_wba`, `zebrafish_larval` (incl. 96-well `WellGridROI` batching & eye vergence), `rodent_wireless` (incl. EzTrack noise-calibrated freezing), and `rodent_tethered_ephys`.
