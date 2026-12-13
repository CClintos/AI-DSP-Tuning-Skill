# 2026-12-13 — Reusing MMM and impulse captures for musical checks

The implementation and manifest examples are in [musical_checks.md](../../helix-rew-tuner/references/musical_checks.md).
Prefer current matched files. No car-specific recommendation follows from the fixtures.

## Why these checks

- [Automotive spatial listening experiments](https://aes.org/publications/elibrary/elibrary-page/?id=22858)
  motivate separate centre, envelopment and movement observations. Electrical pan
  gains are not azimuths. L, R and Both from matched excitation give the real
  cross term. That suffices for a correlated mono pan at arbitrary real gains.
- The [live sound alignment study](https://www.aes.org/e-lib/download.cfm/22366.pdf?ID=22366)
  found timing and spectral effects. It does not establish a universal optimum
  for a cabin. Compare both signs against the unchanged model at every position.
- [Modal decay and masking experiments](https://pubmed.ncbi.nlm.nih.gov/25786924/)
  motivate separate residual versus first and residual versus following note
  readouts. A forced score would conflate the changed output of both notes.
  [REW IR export options](https://www.roomeqwizard.com/help/help_en-GB/html/file.html)
  matter because resetting origin or normalising individual paths changes a
  synthetic sum.
- [Klippel two-tone tests](https://www.klippel.de/fileadmin/klippel/Files/Know_How/Application_Notes/AN_08_3D_Intermodulation_Distortion.pdf)
  inform the low-frequency load experiment. It measures changes at probe
  frequencies. It cannot isolate a specific nonlinear mechanism.
- [Sound and seat vibration experiments](https://aes.org/publications/elibrary/elibrary-page/?id=17134)
  motivate comparing a fixed sensor independently from acoustic level.
- The [polarization identity](https://opg.optica.org/ol/abstract.cfm?uri=ol-2-5-120)
  gives the complex product from intensities. Quadrature uses a right channel
  lagging by a quarter turn on every excited positive frequency. Match periodic
  noise to the RTA FFT and verify using a held-out delayed sum. The extra
  route requirement and finite spatial sampling limit generalisation.

## Conservative candidate projections

For complex filter ratios a and b let k = a conjugate(b). In a band, write
k as its average k0 plus the residual. Let L, R be mean solo powers and X the
real part of the mean cross product from the measured sum. Unknown imaginary
magnitude is at most sqrt(L R - X²). Bound the error in the real part after
filtering by the sum of two quantities.

1. abs(imag(k0)) times that maximum imaginary magnitude.
2. Mean of abs(k-k0) times the geometric mean of solo powers at each bin.

This triangle inequality permits variation of the transfer function across
a band. Apply the pan gains after computing those bounds. They describe the
linear model conditional on the supplied powers. Capture noise, interpolation
error, processor tolerances and unmeasured paths are not included.

The thresholds in the code are review rules. They have not been calibrated
as audibility limits. All new features remain advisory or conservative holds.
