"""
Database module for Manipur Voter Search Application.
Uses SQLite with FTS5 (Full-Text Search) for high performance and zero-cost hosting.
"""

import sqlite3
import os
from typing import List, Dict, Any, Optional

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voters.db")

def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    # Constituencies table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS constituencies (
        state TEXT NOT NULL DEFAULT 'MN',
        ac_no INTEGER NOT NULL,
        ac_name TEXT NOT NULL,
        district TEXT NOT NULL,
        total_voters INTEGER DEFAULT 0,
        male_voters INTEGER DEFAULT 0,
        female_voters INTEGER DEFAULT 0,
        third_gender_voters INTEGER DEFAULT 0,
        polling_stations_count INTEGER DEFAULT 0,
        PRIMARY KEY (state, ac_no)
    )
    """)

    # Migrate legacy constituencies table (ac_no INTEGER PRIMARY KEY) to composite PRIMARY KEY (state, ac_no)
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='constituencies'")
    const_row = cursor.fetchone()
    if const_row and const_row[0] and "PRIMARY KEY (state, ac_no)" not in const_row[0]:
        cursor.execute("PRAGMA table_info(constituencies)")
        existing_cols = {r[1] for r in cursor.fetchall()}
        state_expr = "COALESCE(state, 'MN')" if "state" in existing_cols else "'MN'"
        cursor.execute("ALTER TABLE constituencies RENAME TO constituencies_old")
        cursor.execute("""
        CREATE TABLE constituencies (
            state TEXT NOT NULL DEFAULT 'MN',
            ac_no INTEGER NOT NULL,
            ac_name TEXT NOT NULL,
            district TEXT NOT NULL,
            total_voters INTEGER DEFAULT 0,
            male_voters INTEGER DEFAULT 0,
            female_voters INTEGER DEFAULT 0,
            third_gender_voters INTEGER DEFAULT 0,
            polling_stations_count INTEGER DEFAULT 0,
            PRIMARY KEY (state, ac_no)
        )
        """)
        cursor.execute(f"""
        INSERT INTO constituencies (
            state, ac_no, ac_name, district, total_voters,
            male_voters, female_voters, third_gender_voters, polling_stations_count
        )
        SELECT {state_expr}, ac_no, ac_name, district, total_voters,
               male_voters, female_voters, third_gender_voters, polling_stations_count
        FROM constituencies_old
        """)
        cursor.execute("DROP TABLE constituencies_old")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS roll_ingest_progress (
        state TEXT NOT NULL DEFAULT 'MN',
        ac_no INTEGER NOT NULL,
        part_no INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        voters_count INTEGER DEFAULT 0,
        pdf_path TEXT,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (state, ac_no, part_no)
    )
    """)

    # Voters table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS voters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        epic_no TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        relative_name TEXT,
        relation_type TEXT DEFAULT 'Father',
        house_no TEXT,
        age INTEGER,
        gender TEXT,
        ac_no INTEGER NOT NULL,
        ac_name TEXT NOT NULL,
        part_no INTEGER DEFAULT 1,
        polling_station_name TEXT,
        section_name TEXT,
        status TEXT DEFAULT 'ACTIVE',
        FOREIGN KEY (ac_no) REFERENCES constituencies (ac_no)
    )
    """)

    # Indexes for rapid filtering
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_voters_name ON voters(name)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_voters_epic ON voters(epic_no)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_voters_ac_no ON voters(ac_no)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_voters_relative ON voters(relative_name)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_voters_household ON voters(ac_no, part_no, house_no, age)")

    # FTS5 Virtual Table for full-text search across name, relative_name, epic_no, ac_name
    cursor.execute("""
    CREATE VIRTUAL TABLE IF NOT EXISTS voters_fts USING fts5(
        name,
        relative_name,
        name_en,
        relative_name_en,
        epic_no,
        ac_name,
        polling_station_name,
        content='voters',
        content_rowid='id'
    )
    """)

    # Triggers to keep FTS index synced with voters table
    cursor.execute("""
    CREATE TRIGGER IF NOT EXISTS voters_ai AFTER INSERT ON voters BEGIN
        INSERT INTO voters_fts(rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
        VALUES (new.id, new.name, new.relative_name, COALESCE(new.name_en, ''), COALESCE(new.relative_name_en, ''), new.epic_no, new.ac_name, new.polling_station_name);
    END;
    """)

    cursor.execute("""
    CREATE TRIGGER IF NOT EXISTS voters_ad AFTER DELETE ON voters BEGIN
        INSERT INTO voters_fts(voters_fts, rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
        VALUES ('delete', old.id, old.name, old.relative_name, COALESCE(old.name_en, ''), COALESCE(old.relative_name_en, ''), old.epic_no, old.ac_name, old.polling_station_name);
    END;
    """)

    cursor.execute("""
    CREATE TRIGGER IF NOT EXISTS voters_au AFTER UPDATE ON voters BEGIN
        INSERT INTO voters_fts(voters_fts, rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
        VALUES ('delete', old.id, old.name, old.relative_name, COALESCE(old.name_en, ''), COALESCE(old.relative_name_en, ''), old.epic_no, old.ac_name, old.polling_station_name);
        INSERT INTO voters_fts(rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
        VALUES (new.id, new.name, new.relative_name, COALESCE(new.name_en, ''), COALESCE(new.relative_name_en, ''), new.epic_no, new.ac_name, new.polling_station_name);
    END;
    """)

    # Household and Polling Station Geo tables
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS polling_station_geo (
        ac_no INTEGER NOT NULL,
        part_no INTEGER NOT NULL,
        station_name TEXT NOT NULL,
        latitude REAL NOT NULL,
        longitude REAL NOT NULL,
        source TEXT DEFAULT 'OSM_OVERPASS',
        PRIMARY KEY (ac_no, part_no)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS household_geo (
        ac_no INTEGER NOT NULL,
        part_no INTEGER NOT NULL,
        house_no TEXT NOT NULL,
        normalized_house_no TEXT NOT NULL,
        latitude REAL NOT NULL,
        longitude REAL NOT NULL,
        confidence TEXT DEFAULT 'ALGORITHMIC_BUILDING_PARCEL',
        building_footprint_geojson TEXT,
        PRIMARY KEY (ac_no, part_no, normalized_house_no)
    )
    """)

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_household_geo_lookup ON household_geo(ac_no, part_no, normalized_house_no)")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS candidate_affidavits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        year INTEGER NOT NULL,
        ac_no INTEGER NOT NULL,
        ac_name TEXT NOT NULL,
        name TEXT NOT NULL,
        norm_name TEXT NOT NULL,
        party TEXT NOT NULL,
        is_winner INTEGER DEFAULT 0,
        criminal_cases INTEGER DEFAULT 0,
        education TEXT,
        age INTEGER,
        total_assets_inr INTEGER DEFAULT 0,
        total_assets_display TEXT,
        liabilities_inr INTEGER DEFAULT 0,
        liabilities_display TEXT,
        party_2017 TEXT,
        is_party_switcher INTEGER DEFAULT 0,
        source_url TEXT
    )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_cand_aff_ac_year ON candidate_affidavits(ac_no, year)")

    # Multi-State & Romanized search schema migration
    for tbl in ("constituencies", "voters"):
        cols = {r[1] for r in cursor.execute(f"PRAGMA table_info({tbl})").fetchall()}
        if "state" not in cols:
            cursor.execute(f"ALTER TABLE {tbl} ADD COLUMN state TEXT DEFAULT 'MN'")
        if tbl == "voters":
            if "name_en" not in cols:
                cursor.execute("ALTER TABLE voters ADD COLUMN name_en TEXT DEFAULT ''")
            if "relative_name_en" not in cols:
                cursor.execute("ALTER TABLE voters ADD COLUMN relative_name_en TEXT DEFAULT ''")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_voters_state_ac ON voters(state, ac_no)")

    # Upgrade voters_fts + triggers to include name_en and relative_name_en if missing
    fts_sql_row = cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='voters_fts'").fetchone()
    if fts_sql_row and fts_sql_row[0] and "name_en" not in fts_sql_row[0]:
        cursor.execute("DROP TRIGGER IF EXISTS voters_ai")
        cursor.execute("DROP TRIGGER IF EXISTS voters_ad")
        cursor.execute("DROP TRIGGER IF EXISTS voters_au")
        cursor.execute("DROP TABLE IF EXISTS voters_fts")
        cursor.execute("""
        CREATE VIRTUAL TABLE voters_fts USING fts5(
            name,
            relative_name,
            name_en,
            relative_name_en,
            epic_no,
            ac_name,
            polling_station_name,
            content='voters',
            content_rowid='id'
        )
        """)
        cursor.execute("""
        CREATE TRIGGER voters_ai AFTER INSERT ON voters BEGIN
            INSERT INTO voters_fts(rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
            VALUES (new.id, new.name, new.relative_name, COALESCE(new.name_en, ''), COALESCE(new.relative_name_en, ''), new.epic_no, new.ac_name, new.polling_station_name);
        END;
        """)
        cursor.execute("""
        CREATE TRIGGER voters_ad AFTER DELETE ON voters BEGIN
            INSERT INTO voters_fts(voters_fts, rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
            VALUES ('delete', old.id, old.name, old.relative_name, COALESCE(old.name_en, ''), COALESCE(old.relative_name_en, ''), old.epic_no, old.ac_name, old.polling_station_name);
        END;
        """)
        cursor.execute("""
        CREATE TRIGGER voters_au AFTER UPDATE ON voters BEGIN
            INSERT INTO voters_fts(voters_fts, rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
            VALUES ('delete', old.id, old.name, old.relative_name, COALESCE(old.name_en, ''), COALESCE(old.relative_name_en, ''), old.epic_no, old.ac_name, old.polling_station_name);
            INSERT INTO voters_fts(rowid, name, relative_name, name_en, relative_name_en, epic_no, ac_name, polling_station_name)
            VALUES (new.id, new.name, new.relative_name, COALESCE(new.name_en, ''), COALESCE(new.relative_name_en, ''), new.epic_no, new.ac_name, new.polling_station_name);
        END;
        """)
        cursor.execute("INSERT INTO voters_fts(voters_fts) VALUES('rebuild')")

    conn.commit()
    conn.close()

def update_constituency_stats():
    """Recalculate summary statistics for all constituencies using a single GROUP BY scan."""
    conn = get_connection()
    cursor = conn.cursor()
    rows = cursor.execute("""
        SELECT COALESCE(state, 'MN') AS st,
               ac_no,
               COUNT(*) AS total_voters,
               SUM(CASE WHEN gender = 'M' THEN 1 ELSE 0 END) AS male_voters,
               SUM(CASE WHEN gender = 'F' THEN 1 ELSE 0 END) AS female_voters,
               SUM(CASE WHEN gender = 'O' THEN 1 ELSE 0 END) AS third_gender_voters,
               COUNT(DISTINCT part_no) AS polling_stations_count
        FROM voters
        GROUP BY COALESCE(state, 'MN'), ac_no
    """).fetchall()
    cursor.executemany("""
        UPDATE constituencies
        SET total_voters = ?,
            male_voters = ?,
            female_voters = ?,
            third_gender_voters = ?,
            polling_stations_count = ?
        WHERE COALESCE(state, 'MN') = ? AND ac_no = ?
    """, [(r[2], r[3], r[4], r[5], r[6], r[0], r[1]) for r in rows])
    conn.commit()
    conn.close()
