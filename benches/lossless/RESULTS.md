# Lossless codec results

**Exploratory, shared VM.** [Blood source `2d107f1371`](https://github.com/anomalyco/blood/tree/2d107f137191b2c89b36998034017627a48fbf34), built with compiler v0.0.19. References: flac-1.5.0 and ffmpeg-9.1. One thread on CPU 2. Peak one-minute load: 2.47. These results are excluded from headline counts.

Each cell measures a fresh conversion in memory. Arrows show reference → Blood. Times are medians. The paired ratio and 95% interval come from bbench; above one favors Blood. A/A runs the reference twice. The verdict is the statistical result for the pair. Wide or bimodal controls make a lead less certain.

Each row passed exact sample comparison. The two FFV1 encoders emitted identical packets. Video sizes include each encoder’s configuration record for one frame. Peak RSS covers the process. Blood uses its default allocator; C uses glibc and the codec libraries.

| Input | Operation | ms | Ratio (95%) | A/A (95%) | Verdict | Encoded bytes | Max sample error | Peak MiB |
|:--|:--|--:|:--|:--|:--|--:|--:|--:|
| flac cd | decode | 9.19 → 6.6 | 1.45× [1.3, 2.39] | [0.88, 1.62] Inconclusive (Bimodal) | Faster | 549954 (input) | 0 | 4.11 → 3.7 |
| flac cd | encode vs level 0 | 7.2 → 6.97 | 1.03× [0.88, 1.27] | [0.74, 1.13] Inconclusive (Noisy) | Inconclusive (Bimodal) | 624957 → 540845 (-13.4588%) | 0 | 4.33 → 3.7 |
| flac cd | encode vs level 5 | 12.24 → 6.93 | 1.8× [1.37, 2.45] | [0.83, 1.38] Inconclusive (Bimodal) | Faster | 541531 → 540845 (-0.1267%) | 0 | 4.54 → 3.7 |
| flac cd | encode vs level 8 | 28.19 → 6.88 | 3.89× [2.2, 4.83] | [0.7, 1.38] Inconclusive (Bimodal) | Faster | 539179 → 540845 (+0.309%) | 0 | 4.51 → 3.7 |
| ffv1 foreman | decode | 7.26 → 4.96 | 1.38× [1.23, 1.7] | [0.65, 0.98] Inconclusive (Bimodal) | Faster | 63367 (input) | 0 | 3.39 → 2.08 |
| ffv1 foreman | encode | 8.35 → 3.79 | 2.25× [1.71, 2.81] | [0.73, 1.17] Inconclusive (Bimodal) | Faster | 63367 → 63351 (-0.0252%) | 0 | 6.75 → 2.08 |
| flac hd | decode | 32.89 → 25.31 | 1.32× [1.14, 1.43] | [0.83, 1.01] Inconclusive (Noisy) | Faster | 3476937 (input) | 0 | 10.47 → 10.08 |
| flac hd | encode vs level 0 | 30.62 → 30.37 | 1.04× [0.78, 1.18] | [0.81, 0.97] Inconclusive (Noisy) | Inconclusive (Bimodal) | 3583505 → 3439302 (-4.0241%) | 0 | 10.73 → 10.08 |
| flac hd | encode vs level 5 | 44.28 → 26.12 | 1.67× [1.34, 1.92] | [0.74, 1.21] Inconclusive (Noisy) | Faster | 3468682 → 3439302 (-0.847%) | 0 | 10.9 → 10.08 |
| flac hd | encode vs level 8 | 94.34 → 33.84 | 2.76× [2.49, 3.56] | [0.92, 1.17] Inconclusive (OverlappingCi) | Faster | 3431408 → 3439302 (+0.2301%) | 0 | 10.89 → 10.08 |
| ffv1 park | decode | 134.55 → 99.98 | 1.33× [1.08, 1.38] | [0.82, 1.11] Inconclusive (OverlappingCi) | Faster | 1567770 (input) | 0 | 10.52 → 6.33 |
| ffv1 park | encode | 161.99 → 90.49 | 1.83× [1.61, 1.98] | [0.89, 1.1] Inconclusive (OverlappingCi) | Faster | 1567770 → 1567754 (-0.001%) | 0 | 74.51 → 7.83 |
| ffv1 rush | decode | 96.49 → 71.97 | 1.4× [1.23, 1.48] | [0.98, 1.18] Inconclusive (Noisy) | Faster | 979921 (input) | 0 | 9.89 → 5.83 |
| ffv1 rush | encode | 128.89 → 63.24 | 2.13× [1.85, 2.39] | [0.9, 1.15] Inconclusive (Bimodal) | Faster | 979921 → 979905 (-0.0016%) | 0 | 73.9 → 5.83 |
| flac speech | decode | 20.03 → 20.75 | 1.22× [0.88, 1.49] | [0.85, 1.19] Inconclusive (Bimodal) | Inconclusive (Bimodal) | 1152693 (input) | 0 | 6.21 → 5.83 |
| flac speech | encode vs level 0 | 15.26 → 19.71 | 0.77× [0.62, 1.4] | [0.94, 1.58] Inconclusive (Bimodal) | Inconclusive (Noisy) | 1733947 → 1043820 (-39.8009%) | 0 | 6.98 → 5.7 |
| flac speech | encode vs level 5 | 22.87 → 16.24 | 1.43× [0.88, 1.8] | [0.65, 0.98] Inconclusive (Bimodal) | Inconclusive (Bimodal) | 1129406 → 1043820 (-7.578%) | 0 | 6.64 → 5.7 |
| flac speech | encode vs level 8 | 108.84 → 16.69 | 5.92× [4.75, 6.73] | [0.79, 1.12] Inconclusive (Noisy) | Faster | 1020624 → 1043820 (+2.2727%, larger) | 0 | 6.49 → 5.7 |

[Method and inputs](BUILD.md) · [Raw samples](../../results/v0.0.19/lossless.json)
