# Strap Lab 0.4 • What is possible with a WHOOP 4.0?

**Historical comparison.** See [the v0.9 coaching guide](COACH.md) for the installed daily views and remaining limits. The v0.4 comparison below predates live device work and the four-class model.

Personal analytics review · 12 December 2026 · Germany

**Start with the actual recordings.** A feature advertised for a subscription does not establish that the 4.0 transmits its inputs in a documented format. This build works locally with no WHOOP API calls. Whether this particular second-hand strap can deliver usable records remains untested. Features vary by generation, region, account and firmware.

## 1 • WHOOP first

| WHOOP offering | Local counterpart | Limit or missing input |
| --- | --- | --- |
| One • heart rate and trends | Raw signals, pulse clock, hourly map, personal range, overlays, CSV | Packet layout is experimental. Live and historical readings can overlap. |
| One • sleep need, consistency, debt, coaching | Rest windows, start-time differences, nap log, target bedtime, seven-day shortfall | Quiet wrist time can include wakefulness. No staging, sleep diagnosis, haptic alarm or vendor sleep score. |
| One • recovery, HRV, resting pulse | Overnight median pulse, filtered RMSSD, 28-day personal ranges, self-ratings | Overnight pulse differs from a standardized resting test. No proprietary readiness percentage. |
| One • Strain, activity recognition, heart-rate zones | Configurable bands, duration-weighted points, candidate sustained episodes and weekly comparisons | No activity classifier, metabolic calorie calculation or vendor score. |
| One • Strength Trainer | Session log, sets, reps, weight, external volume, effort and trends | Manual input. No muscle-specific load estimate. |
| One • journal, coaching and weekly plan | Date pairing, editable targets, weekly reviews and rule-based observations | No hosted coach, group challenges or adaptive prescriptions. |
| One • VO₂ max, distance, energy | Manual VO₂ max and distance, compatible Apple XML and TCX imports, food energy log | No VO₂ max derived from the strap or inferred energy expenditure. |
| Peak • Health Monitor | Personal overnight ranges, sensor counts, external readings and data checks | No blood oxygen, degrees Celsius or breaths per minute derived from uncalibrated counts. No alert service. |
| Peak • stress | Self-rated stress vs earlier comparable nights and pulse differences during similar movement | Wrist motion and pulse cannot establish psychological stress. |
| Peak • Healthspan and Pace of Aging | Two-week differences and trends for up to 90 selected days, earlier periods by end date | No biological age, lifespan or disease model. |
| Life • ECG, irregular rhythm notifications and blood pressure | Separate log for externally measured blood pressure | WHOOP markets these with MG. 4.0 cannot supply an MG ECG. No arrhythmia screening or inferred blood pressure. |
| Other services • labs and cycle insights | Cycle-day input and habit tags | No lab interpretation, fertility, pregnancy, contraception or cycle predictions. |

The most useful target on this hardware is the nonclinical functionality of One and Peak. WHOOP Life is the comparison ceiling, not a feature guarantee. No paid service is unlocked by this project.

## 2 • Additional platform comparisons

| Ecosystem and documented feature | Implemented here | Remaining difference |
| --- | --- | --- |
| Apple Watch • Activity rings and Vitals | Three editable goals for overnight time, movement hours and seven-day zone time. Overnight personal ranges. | Movement hours use wrist motion. A wrist sensor does not confirm standing. No active calorie ring or push notifications. |
| Apple • training load and workout effort | Latest seven vs preceding 28 days, effort × minutes, scenario planning | Simple thresholds use five-minute medians. Short bursts can disappear. |
| Apple • sleep duration, timing, interruption estimates | Aligned timing chart, movement episodes, optional logged awake minutes | No Apple sleep score or automatic detection of wakefulness. |
| Apple • Health and device integrations | Selected Apple XML readings, journal, print and CSV | No HealthKit sync, fall detection, hearing, noise, daylight, apnea, emergency calling or watch apps. |
| Google Health / Fitbit • readiness, weekly cardio load | Overnight references, self-ratings, weekly target and load mix | No Fitbit-specific algorithm or clinical evaluation. |
| Google • coach, sleep, nutrition, wellness and GPS | Personal model comparison, habit analysis, food energy, protein, water, mood and TCX workout summaries | No Gemini service, food camera, guided programs, GPS recording, map or stages. |
| Garmin • Training Readiness, training status, HRV | Side-by-side factors, 7/28 comparison, adjustable zone mix and modeled tomorrow | No Garmin EPOC calculation, recovery countdown, acclimation or race prediction. |
| Garmin • Body Battery and stress | Logged energy, historical estimates and comparison error | No continuous energy reserve estimate. |
| Garmin • Health Snapshot, sleep and sports tools | Rolling two-minute pulse and packet check, rest chart, nap logging, lap totals, session effort and pace | No Pulse Ox from the strap, dedicated respiration measurement, onboard navigation, elevation, running dynamics or native FIT parser. |

## 3 • What is distinctive about this implementation?

The reviewed vendor pages do not establish that any idea is unique worldwide. These combinations prioritize auditability and control.

1. **Revisit a spike in context.** Compare pulse against the same time and then against the same time with similar movement. The sustained-difference table repeats its search at 95% coverage and shows how many earlier days support it.
2. **Check a habit claim.** In Experiments set Late dinner, next day, pulse 01–05. Hold Training constant. Compare alternative weekday and signal-quality rules, then inspect the dates and the range obtained by dropping one pair. This is exploratory. A stable association still has possible confounders.
3. **Make a model compete against a simple baseline.** In Review, compare how well the five closest earlier nights estimated your reported energy, stress or mood against the usual historical rating. Each replay uses only prior dates. Lower mean absolute error wins. Self-reports, incomplete logs, later edits and changing routines can distort both estimates.
4. **Separate effort from pulse.** A strength session can have substantial external volume and moderate pulse. Load, volume and measured pulse stay separate. TCX imports stay separate too, so another app cannot silently double a workout.
5. **See how little the hardware reported.** Select Data quality or run the two-minute check. Count usable seconds, gaps, off-wrist flags and accepted intervals. Raw records remain local. Missing data is never interpreted as a low pulse.
6. **Keep the archive reusable.** The date filter suppresses older sensor days in Patterns, and the local APIs, packet records and calculation source allow independent analysis. The filter leaves raw history accessible. Avoid collecting or inspecting a previous owner's measurements.

## 4 • How to validate on the first week

* First 2 minutes • inspect services, live pulse and contact. Review channels and timestamps with the check command. Keep history sync in preview mode.
* First 15 minutes • compare a quiet stretch and an ordinary walk. Verify pulse changes, motion if available, missing sections, charge and clock. Do not equate packet counts with individual beats.
* First night • record actual rest times separately. Compare the next morning against the quiet-wrist rule. Tune the movement threshold or enter a manual interval. Check whether valid RR intervals cover enough of the night.
* First week • log explicit yes and no answers and record ratings independently before looking at estimates. Compare recordings with a trusted reference if available. Do not use this prototype to make medical decisions.
* After five weeks • check seven qualifying recent days and at least 24 qualifying days in the earlier 28. Only interpret estimates alongside the number of earlier observations and data quality.

## 5 • What would unlock more?

| Needed input | Potential next development | Validation gate |
| --- | --- | --- |
| Real 4.0 notifications with device timestamps | Extend missing frame variants and prove backfill continuity | Compare overlapping live and historical sessions using known intervals |
| Sufficiently sampled movement data | Candidate steps, cadence and exercise segmentation | Known step counts across walking, cycling, typing and carrying |
| Reliable reference measurements and calibration | Explore thermal, optical and respiratory signals | Firmware-specific units, expected ranges and independent agreement before naming any physiological measurement |
| Consistent self-reports and longer history | Compare alternative individualized models | Rolling holdout evaluation, calibration and performance across routines |
| Phone GPS or timed GPS exports | Route-aware pace, hills and distance | Explicit location consent and private storage before any route retention |

## Reference material

These public pages describe the feature landscape. They do not validate Strap Lab or document a supported WHOOP hardware API.

* [WHOOP membership comparison](https://www.whoop.com/us/en/membership/) · [Tier details and older devices](https://support.whoop.com/s/article/Membership-Pricing?language=en_US) · [Sleep](https://support.whoop.com/s/article/WHOOP-Sleep?language=en_US) · [Weekly Plan](https://support.whoop.com/s/article/Weekly-Plan?language=en_US) · [Skin temperature](https://www.whoop.com/de/en/thelocker/how-whoop-tracks-skin-temperature/)
* [Apple training load](https://support.apple.com/en-lamr/guide/watch/apde4c07a6cf/watchos) · [Apple sleep score](https://support.apple.com/en-ie/108906) · [Apple Health data](https://support.apple.com/en-ge/guide/iphone/iphbb8259c61/27/ios/27) · [XML export](https://support.apple.com/en-by/guide/iphone/iph5ede58c3d/ios)
* [Google Health feature map](https://support.google.com/product-documentation/answer/17081467?hl=en) · [Readiness](https://support.google.com/googlehealth/answer/14236710?hl=en-ME) · [Cardio load](https://support.google.com/googlehealth/answer/15402655?hl=en-CA) · [TCX export](https://support.google.com/googlehealth/answer/14236615?hl=en-AO)
* [Garmin training status](https://www.garmin.com/en-GB/blog/garmin-training-status-and-how-to-use-it/) · [Readiness](https://www.garmin.com/ar-AE/garmin-technology/running-science/physiological-measurements/training-readiness/) · [Body Battery](https://support.garmin.com/en-GB/?amptopicTag=region_bodybatteryfeature&faq=VOFJAsiXut9K19k1qEn5W5) · [Health Snapshot](https://support.garmin.com/en-US/?faq=PB1duL5p6V64IQwhNvcRK9) · [TCX export](https://support.garmin.com/de-DE/?faq=W1TvTPW8JZ6LfJSfK512Q8)
* [Independent 4.0 protocol observations](https://github.com/andyguzmaneth/whoop4-ble/blob/main/docs/PROTOCOL.md) · [Community wire protocol](https://github.com/wwsqhf/Whoop/blob/main/docs/PROTOCOL.md) · See README for the other community field maps used by the collector.
