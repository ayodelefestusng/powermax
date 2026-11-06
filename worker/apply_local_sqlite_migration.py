import sqlite3

db_path = r'c:\Users\Pro\Desktop\PROJECT\Laundry\myproject\db.sqlite3'
conn = sqlite3.connect(db_path)
cursor = conn.cursor()

# 1. Check myapp_feeder columns
cursor.execute("PRAGMA table_info(myapp_feeder);")
feeder_cols = [r[1] for r in cursor.fetchall()]
if 'publication_status' not in feeder_cols:
    cursor.execute("ALTER TABLE myapp_feeder ADD COLUMN publication_status VARCHAR(20) NOT NULL DEFAULT 'publish';")
    print("Added publication_status to myapp_feeder in SQLite.")
else:
    print("publication_status already in myapp_feeder.")

# 2. Check myapp_transformer
cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='myapp_transformer';")
if not cursor.fetchone():
    cursor.execute("""
        CREATE TABLE myapp_transformer (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feeder_id INTEGER NOT NULL REFERENCES myapp_feeder(id) ON DELETE CASCADE,
            name VARCHAR(255) NOT NULL,
            transformer_code VARCHAR(100) NOT NULL,
            admin_main VARCHAR(254),
            admin_secondary VARCHAR(254),
            is_active BOOLEAN NOT NULL DEFAULT 1,
            publication_status VARCHAR(20) NOT NULL DEFAULT 'publish',
            UNIQUE (feeder_id, transformer_code)
        );
    """)
    print("Created myapp_transformer in SQLite.")
else:
    cursor.execute("PRAGMA table_info(myapp_transformer);")
    tf_cols = [r[1] for r in cursor.fetchall()]
    if 'publication_status' not in tf_cols:
        cursor.execute("ALTER TABLE myapp_transformer ADD COLUMN publication_status VARCHAR(20) NOT NULL DEFAULT 'publish';")
        print("Added publication_status to myapp_transformer in SQLite.")
    else:
        print("publication_status already in myapp_transformer.")

conn.commit()
conn.close()
print("Local SQLite migration complete!")

