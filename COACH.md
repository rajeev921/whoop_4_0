# Strap Lab | Daily coaching

Strap Lab calculates its own experimental estimates for personal fitness and wellness. It is independent of WHOOP, Inc. Do not rely on these results for diagnosis, treatment, clinical monitoring or emergencies.

## Recording, reports and privacy

The [Pixel recorder](ANDROID.md) can record independently and calculate local summaries using the phone's time zone. In an enrolled system the Mac can take over, retrieve strap history and send the detailed report to the Pixel. The Mac calculates that report using calendar days in its own time zone. The last synced report remains available offline. Check its timestamp before interpreting it.

The Mac monitor opens with the daily view above the live signals. The daily summary updates every 30 seconds in a visible tab. Pulse and motion use a faster live feed. Tap a metric and then a day to explore 14 days of history. A striped tick indicates a missing estimate. A solid mark at the bottom can be a measured zero. Where available, comparisons use the median of at least three readings in the previous seven days.

The Pixel also has an [independent seven-day view](ANDROID.md#reading-the-phone-dashboard). The Pixel calculates recovery offline. For each wake date with a synced Pixel rest interval, the Mac uses the phone’s recovery result across Today, history and trends, including pending and insufficient-data states. From 1.44 both devices find sleep with the same rules, so their times usually agree. They can differ slightly, because each device sums up its own readings. Sleep can include quiet time awake.

Pixel recovery uses at least three eligible dates in the 21 days before the wake date. It starts at 50, adds 14 times the mean standardized change in HRV, reversed resting rate and reversed respiratory rate, then adds five times the standardized change in the day’s total sleep, naps included. Duration uses a 60-minute scale floor. The result is limited to 0–100 and rounded to the nearest integer, with ties rounded up. From Pixel 1.22, the paired Mac checks this calculation against the supplied changes before accepting an update.

The methods below describe the independent Mac analysis. Its recovery calculation is the fallback where no Pixel interval is available.

Standalone recordings are saved locally. Paired devices can sync over Wi-Fi. Both devices can upload [encrypted Google Drive backups](BACKUPS.md) when configured. The Mac archive can include journal entries and the Pixel can upload over mobile data.

**Phone snapshot** saves charts and a breathing timer in an unencrypted HTML file. Anyone with a copy can read the embedded health data. Keep HTML, CSV and JSON exports private. Use simulated examples for support requests.

## Vitals and recovery

- Pulse uses one value per observed second, preferring standard pulse, then WHOOP realtime, history and motion. The displayed median covers the last five minutes.
- HRV uses the root mean square of successive beat-interval differences from the single source with the most accepted pairs. Contact failures, duplicates of stored seconds and rejected intervals do not increase that count. It needs 60 accepted pairs, drops intervals outside 300–2,000 ms and differences over 25%, and restarts after contact loss or a gap over three seconds. Missing beats and motion can still bias it.
- Breathing estimates use a frequency peak in the beat intervals, within 7–25 cycles/min and restricted by beat sampling. The two halves of a run of at least 100 seconds must agree within one cycle/min and pass a spectral concentration test. A separate experimental optical rhythm uses two 63-frame windows, five block averages per frame and repeated peaks on at least two channels. It never substitutes for the respiration estimate or triggers an alert. See the [signal processing review](https://pubmed.ncbi.nlm.nih.gov/29990026/).
- Overnight resting rate, HRV and breathing are medians across at least three quiet five-minute bins with 210 or more pulse seconds each. Each bin needs at least 120 seconds of motion coverage and must fall fully within the rest period. The quiet limit is the lower of the personal setting and 10 mg. Frequent movement and wrist rotation exclude bins. In staged reports, each bin must overlap estimated sleep and contain no estimated Awake time. Unclassified gaps cannot supply the entire overnight estimate.
- The Mac fallback recovery estimate is a score out of 100. It needs sleep performance, naps included, and all three night signals together on the day being evaluated and on at least three of the previous 21 nights. The progress display includes the latest qualifying night when it counts toward the next comparison. A ready baseline alone does not produce a score. It starts at 50, adds 14 times the mean standardized change in HRV, reversed resting rate and reversed respiratory rate, and adds 0.35 times the difference between sleep performance and 75. It stays between 0 and 100. Changes use median and scaled median absolute deviation with floors of 8 ms, 4 bpm and 1.5 breaths/min. Each change is clipped to ±3. Resting rate and breathing departures of two such units trigger visible comparisons against your own recent range. These notices have no clinical thresholds and send no external notifications.
- The recorder retains candidate optical signals and raw thermal counts. The [observed field map](https://github.com/ryanbr/noop/blob/main/docs/PROTOCOL_SENSORS.md) does not establish a calibrated conversion for this unit. SpO₂ is manual entry only. No skin temperature in degrees or oxygen percentage is inferred from the strap.

## Sleep

Open **Sleep** and select a wake date to review the last seven days. The report lists each main sleep, plus naps and other separate sleeps. A plan only sets a goal and guides bedtime suggestions. It cannot supply sleep readings, overnight vitals or a recovery score. An optional **Logged rest** in Personal patterns takes priority.

The phone and the Mac decide between asleep and awake with the same rules, in `SleepModel.java` and `sleepmodel.py`. Shared made-up recordings in `tests/sleep_vectors.json` keep the two identical. Each five-minute block gives evidence:

- **Movement** decides. It is the share of the block in which the wrist moved.
- **Pulse** tips the balance. It is compared with the 24 hours before it, from resting (10th percentile) to ordinary daytime (60th percentile). It counts for more when movement is missing. A pulse far above daytime is awake, however still the wrist.
- **Changing between asleep and awake costs evidence**, so a single turn does not end a sleep and one still block does not start one.

Up to 40 minutes awake stays inside one sleep and is shown as a wake-up. Lost signal is not waking up. Sleep can continue across a gap of up to two hours.

- **Main sleep** is the longest one that ends on the local date. It needs three hours, or one hour if it starts before six in the morning.
- **Naps** need at least 20 minutes, movement readings and a pulse near resting. A sleep has ended after 30 minutes awake with the strap worn. Still spells of 10 to 20 minutes, or with a higher pulse, are not counted. The phone asks about them.
- **Corrections** made on the phone always win. They reach the Mac with the next sync and are part of the backup.
- **Daily sleep** adds the main sleep and all naps. Both recovery calculations use this total. HRV, resting pulse and breathing come only from still blocks of the main sleep.
- These rules were tuned on one person’s recordings, with one confirmed night. They have not been validated against reference sleep measurements. Lying awake and very still can look like sleep.

Without a main sleep the signal strip shows recent sensor coverage for up to one hour. For an observed interval the night strip separates three coverage measures. Classified time counts pulse epochs with a stage estimate. Usable five-minute windows require at least 210 seconds of pulse and 120 seconds of motion. Paired coverage counts distinct seconds with complete motion and optical frames at the same sensor clock tick. The strip spans the elapsed portion of the interval after the collection boundary and includes gaps at either end. Coverage measures data availability. It does not measure sleep accuracy.

The four-stage model needs at least 360 populated five-second bins, resamples by median and requires four populated bins per 30-second epoch plus nearby observations. It uses pulse levels and dynamics over several window lengths, decoded with a four-state Viterbi smoother over the 64-tree probability vectors (restarting the feature windows and smoother independently across pulse outages longer than five minutes) and softly weighted by 30-second wrist motion when available (falling back to pure pulse probabilities when motion is absent). A saved plan is independent of an alarm. Performance is estimated sleep minutes divided by the target, capped at 100%, after the interval ends with at least 80% classified. The next suggested bedtime adds up to 60 minutes based on the three most recent days of measured shortfall. Unmeasured nights do not accumulate debt.

A strong wrist movement that conflicts with the decoded stage is left unclassified if isolated. Consecutive strong movements or movement adjacent to a decoded wake are marked awake. These rules leave the other stage labels unchanged. A five-minute window containing strong movement is excluded from overnight vitals.

The classifier is an experimental 64-tree random forest trained on [Walch, 2019, PhysioNet sleep-accel v1.0.0](https://doi.org/10.13026/hmhs-py35) under the [ODC Attribution License](https://opendatacommons.org/licenses/by/1-0/). The data contain wrist pulse from a different device and polysomnography labels. N1/N2 are Light and stages 3/4 are Deep. See the [study](https://doi.org/10.1093/sleep/zsz180). No private recordings were used to train it.

**Accuracy on this strap is unknown.** Five-fold cross-validation on the training dataset separated participants across folds and covered 31 people and 25,200 eligible epochs. Reported pooled accuracy was 56.4%, balanced accuracy 61.4% and macro F1 0.541. Light sleep was often misclassified. The repository lacks the training script and fold assignments needed to reproduce these results. The lower monitor's separate three-stage [SleepECG](https://sleepecg.readthedocs.io/en/stable/classification/) result requires uninterrupted beat intervals. The two algorithms can disagree.

The silent alarm requires an explicit local time and confirmation. It can replace an existing alarm. The recorder waits at most five minutes for an idle transfer channel, checks the strap clock, sends one request and attempts wake-time readback. A disconnect ends the request. Confirmation of a timestamp cannot prove motor operation. Disable is a separate explicit action. Do not rely on the alarm before verifying it on this strap. See [community alarm observations](https://github.com/ryanbr/noop/blob/main/docs/PROTOCOL_ALARMS.md).

## Training and stress

- Heart rate reserve load integrates the fraction of your measured range used in each observed second, clipped to 0–1. Ten minutes halfway from resting to maximum heart rate contribute five equivalent minutes. It requires a measured maximum above resting pulse, a completed night with at least 80% classified, a quiet resting estimate and 600 observed pulse seconds. It stays separate from zone-based strain.
- The activity field has 193 suggestions and accepts your own exercise names. The log records duration and effort. Strength entries include sets, reps per set and added kg. Count a set estimates alternating wrist rotations from a gyroscope axis, requiring opposite ±35°/s excursions at least 0.65 s between counts. Check the result before saving. Static holds and exercises with little wrist movement need manual logging. There is no automatic classification of 193 movements.
- Cardio strain uses observed minutes below zone 1 and in zones 1–5, weighted 0, 1, 2, 3, 5 and 8. The score is 100 × (1 − exp(−weighted minutes / 120)). The default thresholds are 100, 120, 140, 160 and 180 bpm, adjustable in Personal patterns. Muscular strain uses total reps weighted by perceived effort divided by 10, with the same curve and a divisor of 60. Volume independently sums sets × reps × external kg. These are local conventions.
- VO₂ max prefers a logged result. With measured maximum pulse and quiet overnight pulse it can instead estimate 15.3 × maximum / resting pulse, in ml/kg/min. The [heart rate ratio study](https://pubmed.ncbi.nlm.nih.gov/14624296/) has a limited training population. This is an approximation.
- The quiet-period stress estimate compares a quiet five-minute window against four or more earlier quiet windows, up to 288. The score is 1 + 0.45 × standardized pulse − 0.35 × standardized HRV, clipped to 0–3. The current estimate rolls with the page refresh. Activity and missing signals leave gaps. This does not identify emotional stress. The voluntary two-minute breathing guide runs locally.

## Weekly trends

The rolling preview includes today and counts only recorded values. Open Weekly trends to see recorded time, active minutes, estimated sleep and resting pulse as they become available. Fractions in the comparison show how many qualifying days or nights are available against the required minimum. Sleep onset spread uses the largest gap around the clock to keep nearby times on either side of noon or midnight together.

The nine categories follow the [published WHOOP Healthspan contributors](https://www.whoop.com/us/en/thelocker/how-healthspan-on-whoop-helps-you-optimize-longevity/). The report compares two completed seven-day periods in original units. Sleep onset variability and duration need four covered nights. Resting pulse and steps use at least four days. Zone totals require five days of at least eight observed hours. Strength minutes use logged sessions. Steps, lean mass and optional VO₂ max come from the daily log. Missing days can distort comparisons. No biological age, rate of aging or years-of-life estimate is generated.
