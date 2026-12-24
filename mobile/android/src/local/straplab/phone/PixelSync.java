package local.straplab.phone;

import java.lang.ref.WeakReference;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** One authenticated exchange. A Mac receipt is distinct from Drive verification. */
final class PixelSync {
    static final int LIMIT = 128;
    static final int STORAGE_FIELDS = 5, UPLOAD_FIELDS = 9;
    private static final long MAX_EPOCH_SECOND = 253402300799L; // End of UTC year 9999.

    // Owned by the serial sync worker. The Mac omits repeated grants on the
    // same connection. Never carry report capabilities across connections.
    static final class Reports<T> {
        private WeakReference<T> session = new WeakReference<>(null);
        private int count;
        boolean comparison, audit, rests, power, powerDetails, driveAware;
        long nextCheck, nextPower;
        long workouts = WorkoutCopy.UNKNOWN; // last workout change the Mac holds
        private final HashSet<String> reported = new HashSet<>();
        private List<String> pending;

        int fields(T link) {
            if (session.get() != link) {
                session = new WeakReference<>(link);
                count = 0;
                comparison = audit = rests = power = powerDetails = driveAware = false;
                nextCheck = nextPower = 0;
                workouts = WorkoutCopy.UNKNOWN;
                reported.clear();
                pending = null;
            }
            return count;
        }

        // Scope the optimization to one authenticated connection. The next
        // connection always reconciles all outstanding single-use links.
        List<String> unreported(T link, List<String> used) {
            fields(link);
            pending = used;
            List<String> delta = new ArrayList<>();
            for (String id : used) if (!reported.contains(id)) delta.add(id);
            return delta;
        }

        void accept(T link, JSONObject grant, boolean usedAccepted) {
            fields(link);
            if (pending != null && usedAccepted) {
                reported.clear();
                reported.addAll(pending);
            }
            pending = null;
            if (grant == null) return;
            driveAware = grant.has("ownerStamp");
            if (!Boolean.TRUE.equals(grant.opt("storageReport"))) count = 0;
            else count = Boolean.TRUE.equals(grant.opt("uploadReport")) ? UPLOAD_FIELDS : STORAGE_FIELDS;
        }
    }

    static boolean validStorage(long[] counters) {
        if (counters == null || (counters.length != STORAGE_FIELDS && counters.length != UPLOAD_FIELDS))
            return false;
        for (long value : counters) if (value < 0 || value >= (1L << 53)) return false;
        return counters.length == STORAGE_FIELDS || (counters[5] <= MAX_EPOCH_SECOND
                && counters[6] <= 599 && counters[7] <= 12 && counters[8] <= MAX_EPOCH_SECOND);
    }

    // Paired comparison only. Preserve the legacy row for older Mac sessions.
    static JSONArray withRests(JSONArray audit, JSONArray episodes) throws JSONException {
        JSONArray row = new JSONArray(), spans = new JSONArray();
        for (int i=0; i<audit.length(); ++i) row.put(audit.get(i));
        for (int i=0; i<episodes.length(); ++i) {
            JSONObject e = episodes.getJSONObject(i);
            spans.put(new JSONArray().put(e.getLong("start")).put(e.getLong("end"))
                    .put(e.getInt("restMin")));
        }
        return row.put(spans);
    }

    static final class Request {
        final long sentThrough, previousAck, after;
        final long recoverable;
        final JSONObject workouts;
        final byte[] body;

        Request(String source, String mode, long ack, long after, List<Frame> frames) {
            this(source, mode, ack, after, frames, new ArrayList<>());
        }

        Request(String source, String mode, long ack, long after, List<Frame> frames,
                List<String> used) {
            this(source, mode, ack, after, frames, used, false);
        }

        Request(String source, String mode, long ack, long after, List<Frame> frames,
                List<String> used, boolean historyReady) {
            this(source, mode, ack, after, frames, used, historyReady, null);
        }

        Request(String source, String mode, long ack, long after, List<Frame> frames,
                List<String> used, boolean historyReady, long[] storage) {
            this(source, mode, ack, after, frames, used, historyReady, storage, null);
        }

        Request(String source, String mode, long ack, long after, List<Frame> frames,
                List<String> used, boolean historyReady, long[] storage, JSONArray check) {
            this(source,mode,ack,after,frames,used,historyReady,storage,check,null);
        }

        Request(String source, String mode, long ack, long after, List<Frame> frames,
                List<String> used, boolean historyReady, long[] storage, JSONArray check,
                JSONArray power) {
            this(source,mode,ack,after,frames,used,historyReady,storage,check,power,0,null,null);
        }

        Request(String source, String mode, long ack, long after, List<Frame> frames,
                List<String> used, boolean historyReady, long[] storage, JSONArray check,
                JSONArray power, long recoverable, Boolean ownDrive, Frame liveProof) {
            this(source,mode,ack,after,frames,used,historyReady,storage,check,power,recoverable,
                    ownDrive,liveProof,null);
        }

        Request(String source, String mode, long ack, long after, List<Frame> frames,
                List<String> used, boolean historyReady, long[] storage, JSONArray check,
                JSONArray power, long recoverable, Boolean ownDrive, Frame liveProof,
                JSONObject workouts) {
            if (recoverable!=0 && (!frames.isEmpty() || recoverable<=ack)) throw new IllegalArgumentException();
            this.recoverable=recoverable;
            this.workouts=workouts;
            if (!source.matches("[a-f0-9]{32}") || !mode.matches("off|live|claim|standby")
                    || ack < 0 || after < 0 || frames.size() > LIMIT || used.size() > LIMIT) {
                throw new IllegalArgumentException();
            }
            previousAck = ack;
            this.after = after;
            // All variable strings are restricted to ASCII without JSON delimiters.
            StringBuilder buffer = new StringBuilder("{\"v\":1,\"source\":\"").append(source)
                    .append("\",\"mode\":\"").append(mode).append("\",\"after\":").append(after);
            if (historyReady) buffer.append(",\"historyReady\":true");
            if (ownDrive!=null) buffer.append(",\"ownDrive\":").append(ownDrive);
            if (liveProof!=null) {
                if (recoverable==0 || ownDrive==null || !mode.equals("live") ||
                        liveProof.seq<=ack) throw new IllegalArgumentException();
                buffer.append(",\"liveProof\":").append(liveProof.json());
            }
            if (check != null) buffer.append(",\"phoneCheck\":").append(check);
            if (power != null) buffer.append(",\"powerCheck\":").append(power);
            if (workouts != null) buffer.append(",\"workouts\":").append(workouts);
            if (storage != null) {
                if (!validStorage(storage)) throw new IllegalArgumentException();
                buffer.append(",\"rrSources\":true,\"storage\":[");
                for (int i = 0; i < storage.length; i++) {
                    if (i > 0) buffer.append(',');
                    buffer.append(storage[i]);
                }
                buffer.append(']');
            }
            if (!used.isEmpty()) {
                buffer.append(",\"used\":[");
                for (int i = 0; i < used.size(); i++) {
                    if (!used.get(i).matches("[a-f0-9]{32}")) throw new IllegalArgumentException();
                    if (i > 0) buffer.append(',');
                    buffer.append('"').append(used.get(i)).append('"');
                }
                buffer.append(']');
            }
            buffer.append(",\"rows\":[");
            long last = ack;
            for (Frame row : frames) {
                if (row.seq != last + 1) {
                    throw new IllegalArgumentException("Invalid stored frame");
                }
                int position = buffer.length();
                if (last != ack) buffer.append(',');
                buffer.append(row.json());
                if (buffer.length() + 2 > ReverseSession.UPLOAD_LIMIT) {
                    buffer.setLength(position);
                    break;
                }
                last = row.seq;
            }
            sentThrough = last;
            body = buffer.append("]}").toString().getBytes(StandardCharsets.UTF_8);
        }
    }

    static final class Frame {
        final long seq, time;
        final String channel;
        final byte[] raw;

        Frame(long seq, long time, String channel, byte[] raw) {
            this.seq = seq;
            this.time = time;
            this.channel = channel;
            this.raw = raw;
        }

        String json() {
            if (!channel.matches("hr|data|response|battery|history|history-event|history-end") || raw.length == 0
                    || raw.length > 8196 || time <= 0 || seq < 1) {
                throw new IllegalArgumentException("Invalid stored frame");
            }
            return "[" + seq + "," + time + ",\"" + channel + "\",\""
                    + Base64.getEncoder().encodeToString(raw) + "\"]";
        }
    }

    static final class Observation {
        final long id, time;
        final int rrSource;
        final Integer bpm;
        final double[] rr;
        final Double battery;

        Observation(JSONArray row) throws JSONException {
            check(row.length() == 5 || row.length() == 6);
            long source = row.length() == 6 ? integer(row.get(5)) : 2;
            check(source == 2 || (source >= 4 && source <= 7));
            rrSource = (int)source;
            id = integer(row.get(0));
            time = integer(row.get(1));
            check(time > 0 && time <= System.currentTimeMillis() + 300000);
            if (!row.isNull(2)) {
                long rate = integer(row.get(2));
                check(rate >= 1 && rate <= 255);
                bpm = (int)rate;
            } else bpm = null;
            JSONArray beats = row.getJSONArray(3);
            check(beats.length() <= 32);
            rr = new double[beats.length()];
            for (int i = 0; i < rr.length; ++i) {
                rr[i] = beats.getDouble(i);
                check(rr[i] > 0 && rr[i] <= 65535);
            }
            battery = row.isNull(4) ? null : row.getDouble(4);
            check(battery == null || (battery >= 0 && battery <= 100));
        }
    }

    // A replacement snapshot of closed five-minute counters only. It cannot
    // authorize cleanup, supply heartbeats, or advance either replica cursor.
    static long[][] movementRows(JSONArray data, long boundary, long now) throws JSONException {
        check(data.length() <= 16*288 && boundary > 0);
        long[][] rows = new long[data.length()][3];
        long last = 0;
        for (int i=0; i<data.length(); i++) {
            JSONArray row = data.getJSONArray(i);
            check(row.length()==3);
            long t = integer(row.get(0)), covered = integer(row.get(1)), active = integer(row.get(2));
            check(t > last && t%300==0 && t >= (boundary+999)/1000 && t >= now-17*86400
                    && t <= now-300 && covered >= 120 && covered <= 300 && active <= covered);
            rows[i][0] = t;
            rows[i][1] = covered;
            rows[i][2] = active;
            last = t;
        }
        return rows;
    }

    static final class Reply {
        final long ack, verified, macVerified, after, since;
        final String role;
        final JSONObject drive;
        final boolean quiet, usedAccepted, comparison, audit, rests, power, powerDetails;
        final JSONArray movement;
        final JSONObject workouts;
        final HistoryReader.Grant history;
        final boolean more;
        final List<Observation> rows = new ArrayList<>();

        boolean sameGrant(HistoryReader.Grant current) {
            return history == null ? current == null : history.sameArchive(current)
                    && history.cursor == current.cursor && history.pending == current.pending
                    && history.across == current.across;
        }

        boolean unchanged(long localAck, long localVerified, long remote, long boundary,
                          HistoryReader.Grant current) {
            return rows.isEmpty() && ack == localAck && verified == localVerified
                    && after == remote && since == boundary && sameGrant(current);
        }

        Reply(Request request, String json, long highestLocalSeq) throws JSONException {
            JSONObject data = new JSONObject(json);
            check(integer(data.get("v")) == 1);
            role = data.getString("role");
            drive = data.optJSONObject("drive");
            comparison = Integer.valueOf(1).equals(data.opt("phoneCheck"));
            power = Integer.valueOf(1).equals(data.opt("powerCheck"));
            powerDetails = power && Integer.valueOf(1).equals(data.opt("powerDetails"));
            audit = comparison && Integer.valueOf(1).equals(data.opt("recoveryModel"));
            rests = audit && Integer.valueOf(1).equals(data.opt("restModel"));
            movement = comparison ? data.optJSONArray("movement") : null;
            workouts = data.optJSONObject("workouts");
            // Only an explicit no. Without a word the Mac may be showing live charts.
            quiet = Boolean.FALSE.equals(data.opt("watching"));
            usedAccepted = Boolean.TRUE.equals(data.opt("usedAccepted"));
            check(role.matches("mac|pixel|wait"));
            ack = integer(data.get("ack"));
            verified = integer(data.get("verified"));
            macVerified = data.has("macVerified") ? integer(data.get("macVerified")) : 0;
            since = data.has("since") ? integer(data.get("since")) : 0;
            check(since <= System.currentTimeMillis() + 300000);
            // A position past the enrolled wrap comes under its own name, so
            // that older versions of this app keep syncing without it.
            JSONObject plan = data.optJSONObject("historyLater");
            if (plan == null) plan = data.optJSONObject("history");
            history = plan == null ? null : new HistoryReader.Grant(since,
                    integer(plan.get("limit")), integer(plan.get("cursor")),
                    integer(plan.get("pending")), Math.toIntExact(integer(plan.get("wrap"))), 0, 0,
                    Boolean.TRUE.equals(plan.opt("across")));
            after = integer(data.get("after"));
            // An empty exchange can learn the Mac's actual durable Drive
            // import. The phone never sends or fabricates that acknowledgment.
            check(ack <= Math.max(request.sentThrough,request.recoverable) && ack <= highestLocalSeq
                    && verified <= ack && after >= request.after);
            check(data.get("more") instanceof Boolean);
            more = data.getBoolean("more") || (ack < highestLocalSeq &&
                    (request.recoverable==0 || ack>request.previousAck));
            JSONArray incoming = data.getJSONArray("rows");
            check(incoming.length() <= 512);
            long previous = request.after;
            for (int i = 0; i < incoming.length(); i++) {
                Observation item = new Observation(incoming.getJSONArray(i));
                check(item.id > previous && item.id <= after);
                previous = item.id;
                rows.add(item);
            }
        }
    }

    private static void check(boolean ok) throws JSONException {
        if (!ok) throw new JSONException("Invalid Mac sync reply");
    }

    // Never coerce floats, overflowed numbers or strings into a deletion boundary.
    private static long integer(Object value) throws JSONException {
        check(value instanceof Integer || value instanceof Long);
        long number = ((Number)value).longValue();
        check(number >= 0);
        return number;
    }
}
