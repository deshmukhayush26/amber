"""Generates the synthetic "Project Alpha" world.

HOW THIS DATA WAS MADE (disclosure required by the challenge rules)
-------------------------------------------------------------------
* Nothing here comes from a real client, vendor or project. Every company name below is
  fictional and every email address uses the reserved ``.test`` domain.
* The *structure* is hand-designed: 9 fictional vendors, 14 submittals across 8 equipment
  packages, and 8 schedule activities. The mix is chosen so a chase job meets every
  situation we want to test: prompt vendors, a slow vendor, a vague vendor, a silent
  vendor, a submittal chased yesterday, and one the vendor already committed to.
* The seed only changes (a) the dates vendors promise in replies and (b) +/-3 days of
  jitter on each activity's need date.
* Equipment lead times are illustrative round numbers, NOT market data.
"""
from __future__ import annotations

import random
from pathlib import Path

from .db import connect
from .world import SCHEMA

# id, name, slug, reply_profile, reply_delay_days
VENDORS = [
    ("V-01", "Ironvale Switchgear Co.", "ironvale", "prompt", 1),
    ("V-02", "Bluepeak Cooling Systems", "bluepeak", "slow", 4),
    ("V-03", "Northgate Power Systems", "northgate", "prompt", 1),
    ("V-04", "Cedarline Generators", "cedarline", "vague", 1),
    ("V-05", "Halcyon UPS Technologies", "halcyon", "silent", 0),
    ("V-06", "Redfern Busway & Distribution", "redfern", "prompt", 1),
    ("V-07", "Summit Transformer Works", "summit", "prompt", 1),
    ("V-08", "Tidewater Cooling Distribution", "tidewater", "prompt", 1),
    ("V-09", "Orchard Power Controls", "orchard", "prompt", 1),
]

# id, name, need_day, lead_time_days, review_days
ACTIVITIES = [
    ("A-101", "Set 480 V switchgear in electrical room", 95, 63, 14),
    ("A-102", "Set packaged chillers on central plant pad", 82, 56, 14),
    ("A-103", "Install standby generators", 68, 56, 14),
    ("A-104", "Install UPS modules", 60, 42, 14),
    ("A-105", "Install busway risers", 75, 35, 14),
    ("A-106", "Energize medium-voltage transformers", 110, 70, 14),
    ("A-107", "Install cooling distribution units", 70, 42, 14),
    ("A-108", "Install power distribution units", 66, 35, 14),
]

# id, package, title, vendor, due_day, status, promised_day, last_chased_day, activity
SUBMITTALS = [
    ("S-001", "480 V Switchgear", "Product data and shop drawings", "V-01", -12, "not_received", None, None, "A-101"),
    ("S-002", "Packaged Chillers", "Product data", "V-02", -9, "not_received", None, None, "A-102"),
    ("S-003", "Standby Generators", "Shop drawings", "V-04", -7, "not_received", None, None, "A-103"),
    ("S-004", "UPS Modules", "Product data", "V-05", -6, "not_received", None, None, "A-104"),
    ("S-005", "Busway", "Product data", "V-06", -4, "not_received", None, None, "A-105"),
    ("S-006", "Medium-Voltage Transformers", "Factory test reports", "V-07", -3, "not_received", None, None, "A-106"),
    ("S-007", "Cooling Distribution Units", "Product data", "V-08", -2, "not_received", None, -1, "A-107"),
    ("S-008", "Power Distribution Units", "Product data", "V-09", -5, "not_received", 4, None, "A-108"),
    ("S-009", "480 V Switchgear", "Factory test plan", "V-01", 6, "not_received", None, None, "A-101"),
    ("S-010", "Packaged Chillers", "O&M manual", "V-02", 10, "not_received", None, None, "A-102"),
    ("S-011", "Standby Generators", "Product data", "V-04", -20, "approved", None, None, "A-103"),
    ("S-012", "UPS Modules", "Shop drawings", "V-05", -15, "approved", None, None, "A-104"),
    ("S-013", "Busway", "Shop drawings", "V-06", 3, "submitted", None, None, "A-105"),
    ("S-014", "Medium-Voltage Transformers", "Product data", "V-07", -14, "approved", None, None, "A-106"),
]

# id, package, p50, p80, drivers
LEAD_TIMES = [
    ("lt-switchgear", "480 V Switchgear", 63, 84, "factory slot availability|copper and breaker supply|witness test scheduling"),
    ("lt-chillers", "Packaged Chillers", 56, 77, "compressor supply|factory slot availability|refrigerant allocation"),
    ("lt-generators", "Standby Generators", 56, 91, "engine supply|emissions certification|paralleling gear"),
    ("lt-ups", "UPS Modules", 42, 63, "battery cabinet supply|power electronics supply"),
    ("lt-busway", "Busway", 35, 49, "custom run lengths|plating capacity"),
    ("lt-mv-transformers", "Medium-Voltage Transformers", 70, 112, "core steel supply|winding capacity|factory test slot"),
    ("lt-cdu", "Cooling Distribution Units", 42, 56, "pump supply|controls integration"),
    ("lt-pdu", "Power Distribution Units", 35, 49, "breaker supply|metering options"),
]


def build_world(path: str | Path, seed: int = 7) -> None:
    """Create (or recreate) ``world.db`` with the synthetic project."""
    path = Path(path)
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    conn = connect(path)
    conn.executescript(SCHEMA)
    rng = random.Random(seed)
    conn.execute("BEGIN")
    meta = {"sim_day": "0", "seed": str(seed), "data_origin": "synthetic",
            "project": "Project Alpha (synthetic data-center build)"}
    conn.executemany("INSERT INTO meta VALUES(?,?)", meta.items())
    for vid, name, slug, profile, delay in VENDORS:
        conn.execute("INSERT INTO vendors VALUES(?,?,?,?,?)",
                     (vid, name, f"submittals@{slug}.example.test", profile, delay))
    for aid, name, need, lead, review in ACTIVITIES:
        conn.execute("INSERT INTO schedule VALUES(?,?,?,?,?)", (aid, name, need + rng.randint(-3, 3), lead, review))
    for row in SUBMITTALS:
        sid, pkg, title, vid, due, status, promised, chased, act = row
        conn.execute("INSERT INTO submittals VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (sid, pkg, title, vid, due, status, promised, "", chased, act))
    conn.executemany("INSERT INTO lead_times VALUES(?,?,?,?,?)", LEAD_TIMES)
    conn.execute("COMMIT")
    conn.close()
