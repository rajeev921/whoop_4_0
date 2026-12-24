# Project scope and sources

Strap Lab is an independent project for personal fitness tracking and Bluetooth interoperability. WHOOP is a trademark of WHOOP, Inc. Its name identifies compatible hardware. WHOOP, Inc. has no affiliation with this project and does not sponsor or endorse it.

Use only equipment and data you are authorized to access. The recorder uses the device's Bluetooth interfaces. It does not include vendor firmware or log in to the manufacturer's online service. Some optional operations change stream settings, replace an alarm or permit the device to reclaim history. See [operating limits](RUN-OFFLINE.md) before enabling controls.

Measurements, inferred sleep stages and fitness scores can be inaccurate. They are intended for personal wellness trends. Do not rely on them for diagnosis, treatment, clinical monitoring or emergencies.

## Code and distribution

This checkout carries no general permission to redistribute the project or model weights. Existing third-party rights and licenses remain in effect. Keep source, measurement archives and recovery credentials separate. Use synthetic data for support and test reports.

## Protocol references

The following references describe interface facts used to interpret measurements. They are listed for provenance. A link does not grant permission to copy another project's implementation, prose or assets. Preserve required notices and review any additional material before redistribution.

| Component | Reference and scope |
| --- | --- |
| Standard pulse and intervals in `ble_recorder.py` | Bluetooth Heart Rate Measurement (0x2A37) via [Bleak](https://bleak.readthedocs.io/). |
| Vendor transport and charge decoding in `protocol.py` | [Protocol overview](https://github.com/wwsqhf/Whoop/blob/0ef0a96f38ecd36843bbde8cc7efad698fcd9ec0/docs/PROTOCOL.md), [NOOP transport](https://github.com/ryanbr/noop/blob/2a1de7609843b095505274ad6fc811757210be80/docs/PROTOCOL_TRANSPORT.md) and [sensor layouts](https://github.com/ryanbr/noop/blob/2a1de7609843b095505274ad6fc811757210be80/docs/PROTOCOL_SENSORS.md). The [NOOP license](https://github.com/ryanbr/noop/blob/2a1de7609843b095505274ad6fc811757210be80/LICENSE) distinguishes interface facts from original code and documentation. No root license was found for the overview. |
| Live and history decoding in `protocol.py`, `history4.py` and the Android reader | [Compact pulse layout](https://github.com/Asherlc/dofek/blob/45cae50fe065709017697cd978951bd0d83cf585/docs/whoop-ble-protocol.md) with [reference-only terms](https://github.com/Asherlc/dofek/blob/45cae50fe065709017697cd978951bd0d83cf585/LICENSE), [history observations](https://github.com/andyguzmaneth/whoop4-ble/blob/a76ad4576bda9ec76cc6347ff9ad18fbcad1cd88/docs/PROTOCOL.md) under [MIT](https://github.com/andyguzmaneth/whoop4-ble/blob/a76ad4576bda9ec76cc6347ff9ad18fbcad1cd88/LICENSE), [OpenStrap](https://github.com/OpenStrap/research/blob/c6be09c4021546e4693dcf74da25d7b793ff8a40/PROTOCOL.md) under [MIT](https://github.com/OpenStrap/research/blob/c6be09c4021546e4693dcf74da25d7b793ff8a40/LICENSE) and [Whoop-Mac observations](https://github.com/dbuffel/Whoop-Mac/blob/8a23953d8ff529f5d055437d6eba2cf81e975bf9/docs/BLE_REVERSE_ENGINEERING.md) with [separate terms](https://github.com/dbuffel/Whoop-Mac/blob/8a23953d8ff529f5d055437d6eba2cf81e975bf9/LICENSE). |
| Alarm behavior in `alarm4.py` | [Community alarm observations](https://github.com/ryanbr/noop/blob/2a1de7609843b095505274ad6fc811757210be80/docs/PROTOCOL_ALARMS.md). Confirmation of a time does not establish that the motor operated. |

These are reference revisions checked during review. They do not establish which exact revisions informed earlier development. Packet interpretation varies by device and firmware.

## Sleep estimation

The experimental model in `stages.json` was trained with Olivia Walch's [Motion and heart rate from a wrist-worn wearable and labeled sleep from polysomnography, version 1.0.0](https://physionet.org/content/sleep-accel/1.0.0/) (PhysioNet, 2019, [dataset DOI](https://doi.org/10.13026/hmhs-py35)). The database is available under the [Open Data Commons Attribution License 1.0](https://opendatacommons.org/licenses/by/1-0/). See the [original study](https://doi.org/10.1093/sleep/zsz180) and [PhysioNet platform citation](https://doi.org/10.1038/s44360-026-00096-z). Retain this attribution with the model and any public presentation of its results.

No raw training dataset is bundled. The data license covers the database. The archive makes no separate licensing grant for the weights. The optional [SleepECG classifier](https://sleepecg.readthedocs.io/en/stable/classification/) is provided through a separate dependency. Review the licenses of installed libraries, pretrained models and [Android SDK tooling](ANDROID-REBUILD.md#trusted-android-tooling) before distributing builds.

## Exercise recognition

The small movement model in `ExerciseModel.java` was fitted for this project on windows computed from four public sets of labelled wrist recordings. None of the recordings is bundled. Retain these credits with the model.

| Dataset | Licence |
| --- | --- |
| [MHEALTH](https://doi.org/10.24432/C5TW22), O. Banos, R. Garcia and A. Saez, UCI Machine Learning Repository | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| [PAMAP2 Physical Activity Monitoring](https://doi.org/10.24432/C5NW2H), A. Reiss, UCI Machine Learning Repository | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| [Wrist PPG During Exercise 1.0.0](https://physionet.org/content/wrist/1.0.0/), D. Jarchi and A. Casson, PhysioNet | [ODC-By 1.0](https://opendatacommons.org/licenses/by/1-0/) |
| [Exercise Recognition from Wearable Sensors (RecoFit)](https://github.com/microsoft/Exercise-Recognition-from-Wearable-Sensors), D. Morris, T. S. Saponas, A. Guillory and I. Kelner, Microsoft | [CDLA-Permissive-2.0](https://cdla.dev/permissive-2-0/) |

The recordings were resampled, cut into windows and reduced to features before fitting. Their authors do not endorse this project or its results.
