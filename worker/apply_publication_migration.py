import sys
import os
from pathlib import Path
from datetime import datetime, timezone
from dotenv import dotenv_values

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, text

# Load DB URL directly from worker/.env
env_path = Path(__file__).resolve().parent.parent / '.env'
env_vals = dotenv_values(env_path)
db_url = env_vals.get('DATABASE_URL')
if db_url and db_url.startswith('postgres://'):
    db_url = db_url.replace('postgres://', 'postgresql://', 1)

print(f"Connecting to database...")
engine = create_engine(db_url)

def run_migration():
    with engine.begin() as conn:
        dialect_name = engine.dialect.name
        print(f"Connected. Dialect: {dialect_name}")

        # 1. Add publication_status column to myapp_feeder
        print("Adding publication_status to myapp_feeder...")
        if dialect_name == "postgresql":
            conn.execute(text("""
                ALTER TABLE myapp_feeder 
                ADD COLUMN IF NOT EXISTS publication_status VARCHAR(20) NOT NULL DEFAULT 'publish';
            """))
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS myapp_feeder_publication_status_idx 
                ON myapp_feeder(publication_status);
            """))
        else:
            try:
                conn.execute(text("""
                    ALTER TABLE myapp_feeder 
                    ADD COLUMN publication_status VARCHAR(20) NOT NULL DEFAULT 'publish';
                """))
            except Exception as e:
                print(f"Note (feeder column might exist): {e}")

        # 2. Add publication_status column to myapp_transformer
        print("Adding publication_status to myapp_transformer...")
        if dialect_name == "postgresql":
            conn.execute(text("""
                ALTER TABLE myapp_transformer 
                ADD COLUMN IF NOT EXISTS publication_status VARCHAR(20) NOT NULL DEFAULT 'publish';
            """))
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS myapp_transformer_publication_status_idx 
                ON myapp_transformer(publication_status);
            """))
        else:
            try:
                conn.execute(text("""
                    ALTER TABLE myapp_transformer 
                    ADD COLUMN publication_status VARCHAR(20) NOT NULL DEFAULT 'publish';
                """))
            except Exception as e:
                print(f"Note (transformer column might exist): {e}")

        # 3. Ensure any existing rows have 'publish'
        print("Backfilling publication_status = 'publish' for any NULL values...")
        conn.execute(text("UPDATE myapp_feeder SET publication_status = 'publish' WHERE publication_status IS NULL OR publication_status = ''"))
        conn.execute(text("UPDATE myapp_transformer SET publication_status = 'publish' WHERE publication_status IS NULL OR publication_status = ''"))

        # 4. Check if DailyFeederMetric, Incident, and IncidentSequence exist (from 0049)
        if dialect_name == "postgresql":
            print("Checking/ensuring 0049 tables exist...")
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS myapp_incidentsequence (
                    id BIGSERIAL PRIMARY KEY,
                    date DATE NOT NULL UNIQUE,
                    last_sequence INTEGER NOT NULL DEFAULT 0
                );
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS myapp_incident (
                    id BIGSERIAL PRIMARY KEY,
                    tracking_id VARCHAR(64) NOT NULL UNIQUE,
                    contact_email VARCHAR(254) NOT NULL,
                    incident_date TIMESTAMPTZ NOT NULL,
                    incident_type VARCHAR(50) NOT NULL,
                    custom_description TEXT,
                    status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
                    approval VARCHAR(20) NOT NULL DEFAULT 'PENDING',
                    rejection_reason TEXT,
                    resolution_notes TEXT,
                    feeder_id BIGINT NOT NULL REFERENCES myapp_feeder(id) ON DELETE CASCADE,
                    transformer_id BIGINT NOT NULL REFERENCES myapp_transformer(id) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS myapp_dailyfeedermetric (
                    id BIGSERIAL PRIMARY KEY,
                    date DATE NOT NULL,
                    total_uptime_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    total_outage_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    outage_count INTEGER NOT NULL DEFAULT 0,
                    business_uptime_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    family_uptime_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    weekend_uptime_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    overnight_uptime_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    feeder_id BIGINT NOT NULL REFERENCES myapp_feeder(id) ON DELETE CASCADE,
                    CONSTRAINT myapp_dailyfeedermetric_feeder_date_uniq UNIQUE (feeder_id, date)
                );
            """))

        # 5. Record migrations in django_migrations
        print("Recording migrations in django_migrations...")
        now = datetime.now(timezone.utc)
        for mig_name in ["0049_incidentsequence_incident_dailyfeedermetric", "0050_feeder_transformer_publication_status"]:
            exists = conn.execute(
                text("SELECT id FROM django_migrations WHERE app = 'myapp' AND name = :name"),
                {"name": mig_name}
            ).fetchone()
            if not exists:
                conn.execute(
                    text("INSERT INTO django_migrations (app, name, applied) VALUES ('myapp', :name, :applied)"),
                    {"name": mig_name, "applied": now}
                )
                print(f"Recorded migration {mig_name} in django_migrations.")
            else:
                print(f"Migration {mig_name} already recorded.")

    print("Migration finished successfully!")

if __name__ == "__main__":
    run_migration()

