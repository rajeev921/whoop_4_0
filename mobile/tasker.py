"""Generate one private Tasker profile. Contains account metadata, never keys.

The Tasker task is a transfer adapter. Its event deliberately has no extras.
All paths are constructed locally, in Tasker's cache. The receiving app checks
the caller UID via Android's ContentProvider.getCallingPackage().
"""
import hashlib
import re
import xml.etree.ElementTree as ET

from drive_api import PHONE_ROOT

ACTION = "local.straplab.phone.TASKER_BACKUP"
PROFILE = "StrapLab136.prf.xml"
URI = "content://local.straplab.phone.tasker"

# Tasker Java Code uses BeanShell. Use only its pre-generics subset.
TAKE = r"""
import android.os.Bundle;
import java.io.*;
tasker.setVariable("slop","idle");
tasker.setVariable("slticket",null);
tasker.setVariable("slpath",null);
tasker.setVariable("slfile",null);
tasker.setVariable("gd_id",null);
tasker.setVariable("gd_id1",null);
uri = android.net.Uri.parse("@URI@");
resolver = context.getContentResolver();
request = new Bundle();
request.putString("owner","@OWNER@");
job = resolver.call(uri,"take",null,request);
if (job != null && job.getBoolean("ok")) {
    ticket = job.getString("ticket");
    file = job.getString("file");
    length = job.getInt("length");
    if (!ticket.matches("[a-f0-9]{32}") || length < 0 || length > 5242880)
        throw new IOException("Invalid request");
    temp = new File(context.getCacheDir(),"straplab-" + ticket + ".slp");
    if (temp.exists()) throw new IOException("Cache collision");
    if (length > 0) {
        if (!file.matches("[0-9a-f]{32}\\.slp")) throw new IOException("Invalid object");
        stream = new FileOutputStream(temp);
        try {
            int offset = 0;
            while (offset < length) {
                request.putInt("offset",offset);
                part = resolver.call(uri,"read",ticket,request);
                if (part == null || !part.getBoolean("ok")) throw new IOException("Expired");
                data = part.getByteArray("bytes");
                if (data.length < 1 || data.length > length-offset) throw new IOException("Size");
                stream.write(data);
                offset += data.length;
            }
        } catch (Exception failed) {
            temp.delete();
            throw failed;
        } finally { stream.close(); }
    } else if (!file.matches("[a-zA-Z0-9_-]{10,256}")) throw new IOException("Invalid id");
    tasker.setVariable("slticket",ticket);
    tasker.setVariable("slfile",file);
    tasker.setVariable("slpath",temp.getAbsolutePath());
    tasker.setVariable("slop",length > 0 ? "upload" : "download");
}
"""

FINISH = r"""
import android.os.Bundle;
import java.io.*;
ticket = tasker.getVariable("slticket");
if (ticket == null || !ticket.matches("[0-9a-f]{32}")) throw new IOException("No request");
uri = android.net.Uri.parse("@URI@");
resolver = context.getContentResolver();
temp = new File(context.getCacheDir(),"straplab-" + ticket + ".slp");
result = new Bundle();
try {
    fault = tasker.getVariable("err");
    if (fault != null && fault.length() > 0 && !"0".equals(fault)) {
        text = String.valueOf(tasker.getVariable("errmsg")).toLowerCase(java.util.Locale.US);
        kind = "unknown";
        if (text.indexOf("storagequota") >= 0 || text.indexOf("storage full") >= 0) kind = "storage";
        else if (text.indexOf("dailylimit") >= 0 || text.indexOf("daily limit") >= 0) kind = "daily";
        else if (text.indexOf("429") >= 0 || text.indexOf("rate") >= 0 ||
                 text.indexOf("quota") >= 0 || text.indexOf("too many") >= 0) kind = "rate";
        else if (text.indexOf("401") >= 0 || text.indexOf("403") >= 0 ||
                 text.indexOf("permission") >= 0 || text.indexOf("auth") >= 0) kind = "access";
        else if (text.indexOf("503") >= 0) kind = "service";
        result.putString("error",kind);
        m = java.util.regex.Pattern.compile("retry-after[: =]+([0-9]{1,6})").matcher(text);
        if (m.find()) result.putInt("after",Math.min(86400,Integer.parseInt(m.group(1))));
    } else if ("upload".equals(tasker.getVariable("slop"))) {
        id = tasker.getVariable("gd_id1");
        if (id == null || !id.matches("[a-zA-Z0-9_-]{10,256}")) id = tasker.getVariable("gd_id");
        if (id == null || !id.matches("[a-zA-Z0-9_-]{10,256}")) throw new IOException("Missing file ID");
        result.putString("id",id);
    } else {
        if (!temp.isFile() || temp.length() <= 60 || temp.length() > 5242880) throw new IOException("Bad size");
        stream = new FileInputStream(temp);
        try {
            data = new byte[65536];
            int offset = 0;
            int n = 0;
            while ((n = stream.read(data)) > 0) {
                part = new Bundle();
                part.putInt("offset",offset);
                part.putByteArray("bytes",java.util.Arrays.copyOf(data,n));
                ack = resolver.call(uri,"write",ticket,part);
                if (ack == null || !ack.getBoolean("ok")) throw new IOException("Expired");
                offset += n;
            }
            if (offset != temp.length()) throw new IOException("Truncated");
        } finally { stream.close(); }
    }
} catch (Exception failed) {
    result.putString("error","unknown");
} finally {
    temp.delete();
    resolver.call(uri,"finish",ticket,result);
    tasker.setVariable("slop","done");
}
"""


def _field(parent, name, value):
    ET.SubElement(parent, name).text = str(value)


def _args(node, values):
    for number, value in enumerate(values):
        slot = f"arg{number}"
        if isinstance(value, int):
            ET.SubElement(node, "Int", sr=slot, val=str(value))
        elif isinstance(value, tuple):
            bundle = ET.SubElement(node, "Bundle", sr=slot)
            fields = ET.SubElement(bundle, "Vals", sr="val")
            key = "net.dinglisch.android.tasker.RELEVANT_VARIABLES"
            variables = ET.Element("StringArray", sr="")
            for i, label in enumerate(value):
                _field(variables, f"_array_{key}{i}", label)
            _field(fields, key, ET.tostring(variables, encoding="unicode"))
            _field(fields, key + "-type", "[Ljava.lang.String;")
        else:
            ET.SubElement(node, "Str", sr=slot, ve="3").text = value


def profile(account, stamp):
    """Render a profile for one already enrolled private Drive."""
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", account):
        raise ValueError("Invalid Drive account")
    if not re.fullmatch(r"[a-f0-9]{64}", stamp):
        raise ValueError("Invalid enrollment")
    root = ET.Element("TaskerData", sr="", dvi="1", tv="6.6.18")
    profile = ET.SubElement(root, "Profile", sr="prof1361", ve="2")
    task = ET.SubElement(root, "Task", sr="task1362")
    for item, number in ((profile, 1361), (task, 1362)):
        _field(item, "cdate", 1797936000000)
        _field(item, "edate", 1797936000000)
        _field(item, "id", number)
    _field(profile, "mid0", 1362)
    _field(profile, "nme", "Strap Lab Backup")
    event = ET.SubElement(profile, "Event", sr="con0", ve="2")
    _field(event, "code", 599)
    _field(event, "pri", 0)
    _args(event, [ACTION, 0, 0, "", "", 3])
    _field(task, "nme", "Strap Lab Transfer")
    _field(task, "pri", 100)

    def action(code, *values, continued=False, when=None):
        step = ET.SubElement(task, "Action", sr=f"act{len(task.findall('Action'))}", ve="7")
        _field(step, "code", code)
        if continued:
            _field(step, "se", "false")
        _args(step, values)
        if when:
            conditions = ET.SubElement(step, "ConditionList", sr="if")
            condition = ET.SubElement(conditions, "Condition", sr="c0", ve="3")
            _field(condition, "lhs", "%slop")
            _field(condition, "op", 0)
            _field(condition, "rhs", when)

    def java(code):
        action(474, code.replace("@URI@", URI).replace("@OWNER@", stamp).strip(), "", 0)

    java(TAKE)
    # Pressing Play before enabling the bridge prompts once for file-scoped
    # access. Regular transfers already specify the selected Drive account.
    action(327, ("%gd_account\nAccount\nDrive account",), account, 0, when="idle")
    action(37, when="upload")
    action(321, ("%gd_id()\nFile ID\nDrive file ID",), account, "%slpath", "%slfile",
           PHONE_ROOT, "Strap Lab encrypted backup", 0, 0, "application/octet-stream", continued=True)
    java(FINISH)
    action(38)
    action(37, when="download")
    action(326, ("%gd_path()\nPath\nDownloaded file",), account, 0, "%slfile", "", "",
           "%slpath", continued=True)
    java(FINISH)
    action(38)
    ET.indent(root, space="\t")
    return ET.tostring(root, encoding="utf-8", short_empty_elements=False)


def enrollment(drive):
    """Use only the already configured private Drive. Do not copy its token."""
    drive.check()
    account = drive._read("/drive/v3/about", fields="user(permissionId,emailAddress)")["user"]
    stamp = hashlib.sha256(("straplab-owner-v1:" + account["permissionId"]).encode("ascii")).hexdigest()
    if stamp != drive.owner_stamp():
        raise ValueError("Drive enrollment changed")
    root = drive._read("/drive/v3/files/root", fields="id")["id"]
    existing = drive._list(root, PHONE_ROOT)
    if existing:
        if len(existing) != 1 or existing[0]["mimeType"] != "application/vnd.google-apps.folder":
            raise ValueError("Ambiguous backup folder")
        drive._validate(existing[0], root)
    return account["emailAddress"], stamp


def for_drive(drive):
    account, stamp = enrollment(drive)
    return profile(account, stamp), stamp


def main():
    """Write a private import file only after matching the paired key enrollment."""
    import argparse
    from contextlib import closing
    import os
    from pathlib import Path
    import sqlite3
    import drive_api
    import station

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Private output directory")
    args = parser.parse_args()
    vault = station.BASE / "Vault"
    with drive_api.background_session(vault, scheduled=False) as drive:
        xml, stamp = for_drive(drive)
    path = (vault / "pixel-grants.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True)) as db:
        if not db.execute("SELECT 1 FROM phone_drive WHERE owner=?", (stamp,)).fetchone():
            raise ValueError("The paired enrollment does not match this Drive")
    destination = args.out / PROFILE
    with os.fdopen(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(xml)
    print("Private Tasker import file created. Keep it with the installer.")


if __name__ == "__main__":
    main()
