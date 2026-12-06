import os
import smtplib
import logging
import pytz
import requests
from datetime import datetime, time, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from sqlalchemy import text

from worker.celery_app import celery_app
from worker.db import engine
from worker.logging_config import setup_celery_logging

# Set up Celery logging (celery.log & stdout)
logger = setup_celery_logging(__name__)

# Evolution API Credentials
EVOLUTION_API_URL = os.getenv("EVOLUTION_API_URL", "https://vectra-evolution-api2.qgmg5v.easypanel.host")
EVOLUTION_API_KEY = os.getenv("EVOLUTION_API_KEY", "4296843w3C4wwC977eeerr415CAwwed")
POWER_INSTANCE = os.getenv("POWER_INSTANCE", "feeder_tracking")

class FeederObj:
    def __init__(self, id, name, contact_phone, band=None):
        self.id = id
        self.name = name
        self.contact_phone = contact_phone
        self.band = band

def format_time_colon(dt):
    """
    Format a datetime object to h:mmam/pm in Africa/Lagos timezone (e.g. 5:13am, 12:41pm).
    """
    lagos_tz = pytz.timezone("Africa/Lagos")
    if dt.tzinfo:
        dt = dt.astimezone(lagos_tz)
    else:
        dt = lagos_tz.localize(dt)
    h_12 = dt.strftime("%I")
    minute = dt.strftime("%M")
    ampm = dt.strftime("%p").lower()
    h_12 = str(int(h_12))  # strip leading zero
    return f"{h_12}:{minute}{ampm}"

def format_duration_short(td):
    """
    Format a timedelta object to e.g. 4h 40m or 31m.
    """
    total_seconds = int(td.total_seconds())
    if total_seconds < 0:
        total_seconds = 0
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    if hours > 0:
        if minutes > 0:
            return f"{hours}h {minutes}m"
        return f"{hours}h"
    else:
        return f"{minutes}m"

def format_supply_log_duration(td):
    """
    Format a timedelta object to e.g. 5 mins or 41 mins.
    """
    total_seconds = int(td.total_seconds())
    if total_seconds < 0:
        total_seconds = 0
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    if hours > 0:
        if minutes > 0:
            return f"{hours}h {minutes}m"
        return f"{hours}h"
    else:
        if minutes <= 1:
            return "1 min"
        return f"{minutes} mins"

def format_last_status_duration(td):
    """
    Format a timedelta object to e.g. 1min or 5mins or 1h 45m.
    """
    total_seconds = int(td.total_seconds())
    if total_seconds < 0:
        total_seconds = 0
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    if hours > 0:
        if minutes > 0:
            return f"{hours}h {minutes}m"
        return f"{hours}h"
    else:
        if minutes <= 1:
            return "1min"
        return f"{minutes}mins"

def format_time_dot(dt):
    """
    Format a datetime object to h.mmam/pm in Africa/Lagos timezone (e.g. 5.13am, 12.41pm).
    """
    lagos_tz = pytz.timezone("Africa/Lagos")
    if dt.tzinfo:
        dt = dt.astimezone(lagos_tz)
    else:
        dt = lagos_tz.localize(dt)
    h_12 = dt.strftime("%I")
    minute = dt.strftime("%M")
    ampm = dt.strftime("%p").lower()
    h_12 = str(int(h_12))  # strip leading zero
    return f"{h_12}.{minute}{ampm}"

def format_duration(td):
    """
    Format a timedelta object to Xhr(s) Ymin(s) (e.g. 1hr 23mins, 4hrs 40mins).
    """
    total_seconds = int(td.total_seconds())
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    
    parts = []
    if hours > 0:
        h_str = "hr" if hours == 1 else "hrs"
        parts.append(f"{hours}{h_str}")
    if minutes > 0 or not parts:
        m_str = "min" if minutes == 1 else "mins"
        parts.append(f"{minutes}{m_str}")
    return " ".join(parts)

def clean_and_format_whatsapp_recipients(raw_primary, raw_group=None):
    import re
    recipients = []

    def process_item(item):
        item = str(item).strip()
        if not item:
            return None
        # WhatsApp group ID
        if "@g.us" in item or "@us" in item:
            clean_g = re.sub(r'\s+', '', item)
            return clean_g if clean_g.endswith("@g.us") else f"{clean_g}@g.us"
        
        # Phone number cleanup
        p_clean = re.sub(r'[\+\s\-\(\)]', '', item)
        if p_clean.startswith('0') and len(p_clean) == 11 and p_clean.isdigit():
            p_clean = '234' + p_clean[1:]
        if p_clean.isdigit():
            return f"{p_clean}@s.whatsapp.net"
        elif "@" in p_clean:
            return p_clean
        return None

    if raw_primary:
        for part in re.split(r'[,\n;\r]+', str(raw_primary)):
            formatted = process_item(part)
            if formatted and formatted not in recipients:
                recipients.append(formatted)

    if raw_group:
        for part in re.split(r'[,\n;\r]+', str(raw_group)):
            formatted = process_item(part)
            if formatted and formatted not in recipients:
                recipients.append(formatted)

    return recipients


def send_whatsapp_power_message(number: str, message_body: str, feeder_id=None, feeder_name=None, recipients_override=None):
    """
    Send a text message via Evolution API.
    Recipients are resolved from recipients_override when provided, otherwise from the exact feeder
    when its ID or name is supplied. Phone/name lookup remains as a fallback for legacy callers.
    """
    base_url = EVOLUTION_API_URL.rstrip('/')
    url = f"{base_url}/message/sendText/{POWER_INSTANCE}"
    headers = {
        "apikey": EVOLUTION_API_KEY,
        "Content-Type": "application/json"
    }
    
    recipients = []
    if recipients_override:
        raw_override = ",".join(str(r) for r in recipients_override) if isinstance(recipients_override, (list, tuple, set)) else str(recipients_override)
        recipients = clean_and_format_whatsapp_recipients(raw_override)
        logger.info(f"WhatsApp recipients override applied: {recipients}")
    elif feeder_id is not None or feeder_name:
        try:
            with engine.connect() as conn:
                if feeder_id is not None:
                    row = conn.execute(
                        text("""SELECT whatsapp_primary, whatsapp_group, primary_recipient
                                 FROM myapp_feeder WHERE id = :feeder_id"""),
                        {"feeder_id": feeder_id}
                    ).fetchone()
                else:
                    row = conn.execute(
                        text("""SELECT whatsapp_primary, whatsapp_group, primary_recipient
                                 FROM myapp_feeder
                                 WHERE LOWER(TRIM(name)) = LOWER(TRIM(:feeder_name))
                                 LIMIT 1"""),
                        {"feeder_name": feeder_name}
                    ).fetchone()
                if row:
                    wp_primary, wp_group, legacy_recipients = row
                    recipients = clean_and_format_whatsapp_recipients(wp_primary, wp_group)
                    if not recipients and legacy_recipients:
                        recipients = clean_and_format_whatsapp_recipients(legacy_recipients)
            logger.info(f"WhatsApp recipients for feeder {feeder_id or feeder_name}: {recipients}")
        except Exception as db_err:
            logger.error(f"Failed to lookup WhatsApp recipients for feeder {feeder_id or feeder_name}: {db_err}")

    if not recipients and number:
        clean_num = str(number).strip()
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    text("""SELECT whatsapp_primary, whatsapp_group, primary_recipient
                             FROM myapp_feeder
                             WHERE LOWER(TRIM(name)) = LOWER(TRIM(:num))
                                OR registered_phone = :clean
                                OR msisdn = :clean
                                OR sim_serial = :clean
                                OR registered_phone = :num
                             LIMIT 1"""),
                    {"num": clean_num, "clean": clean_num.replace("+", "").strip()}
                ).fetchone()
                if row:
                    wp_primary, wp_group, legacy_recipients = row
                    recipients = clean_and_format_whatsapp_recipients(wp_primary, wp_group)
                    if not recipients and legacy_recipients:
                        recipients = clean_and_format_whatsapp_recipients(legacy_recipients)
            logger.info(f"WhatsApp recipients for {number}: {recipients}")
        except Exception as db_err:
            logger.error(f"Failed to lookup WhatsApp recipients for {number}: {db_err}")

    # Fallback: if no recipients found in DB, use default primaries + default groups
    if not recipients:
        default_primaries = "2348021299221, 2349068770054"
        default_groups = "120363410539285836@g.us, 120363429032532411@g.us, 120363429460546485@g.us"
        recipients = clean_and_format_whatsapp_recipients(default_primaries, default_groups)
        
    last_response = None
    for recipient in recipients:
        logger.info(f"Sending WhatsApp power alert to {recipient}")
        payload = {
            "number": recipient,
            "text": message_body,
            "linkPreview": False
        }
        logger.info(f"Payload: {payload}")
        
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=15)
            logger.info(f"WhatsApp power alert sent to {recipient}. Status code: {response.status_code}")
            if response.status_code in [200, 201]:
                resp_json = response.json()
                if last_response is None:
                    last_response = resp_json
            else:
                logger.error(f"Evolution API Error ({response.status_code}) for {recipient}: {response.text}")
        except Exception as e:
            logger.error(f"Failed to send WhatsApp power alert to {recipient}: {e}", exc_info=True)
            
    return last_response


def send_whatsapp_power_media(
    image_path: str,
    caption: str = "",
    number: str = None,
    feeder_id=None,
    feeder_name=None,
    recipients_override=None
):
    """
    Send an image/infographic message via Evolution API (/message/sendMedia/{POWER_INSTANCE}).
    Recipients are resolved from the feeder's whatsapp_primary and whatsapp_group fields,
    or from recipients_override if provided.
    """
    import base64
    base_url = EVOLUTION_API_URL.rstrip('/')
    url = f"{base_url}/message/sendMedia/{POWER_INSTANCE}"
    headers = {
        "apikey": EVOLUTION_API_KEY,
        "Content-Type": "application/json"
    }

    if not os.path.exists(image_path):
        logger.error(f"Image path does not exist: {image_path}")
        return None

    with open(image_path, "rb") as f:
        b64_data = base64.b64encode(f.read()).decode("utf-8")

    recipients = []
    if recipients_override:
        for r in recipients_override:
            recipients.extend(clean_and_format_whatsapp_recipients(r))
    elif feeder_id is not None or feeder_name:
        try:
            with engine.connect() as conn:
                if feeder_id is not None:
                    row = conn.execute(
                        text("""SELECT whatsapp_primary, whatsapp_group, primary_recipient
                                 FROM myapp_feeder WHERE id = :feeder_id"""),
                        {"feeder_id": feeder_id}
                    ).fetchone()
                else:
                    row = conn.execute(
                        text("""SELECT whatsapp_primary, whatsapp_group, primary_recipient
                                 FROM myapp_feeder
                                 WHERE LOWER(TRIM(name)) = LOWER(TRIM(:feeder_name))
                                 LIMIT 1"""),
                        {"feeder_name": feeder_name}
                    ).fetchone()
                if row:
                    wp_primary, wp_group, legacy_recipients = row
                    recipients = clean_and_format_whatsapp_recipients(wp_primary, wp_group)
                    if not recipients and legacy_recipients:
                        recipients = clean_and_format_whatsapp_recipients(legacy_recipients)
            logger.info(f"WhatsApp media recipients for feeder {feeder_id or feeder_name}: {recipients}")
        except Exception as db_err:
            logger.error(f"Failed to lookup WhatsApp media recipients for feeder {feeder_id or feeder_name}: {db_err}")

    if not recipients and number:
        clean_num = str(number).strip()
        recipients = clean_and_format_whatsapp_recipients(clean_num)

    if not recipients:
        default_primaries = "2348021299221, 2349068770054"
        default_groups = "120363410539285836@g.us, 120363429032532411@g.us, 120363429460546485@g.us"
        recipients = clean_and_format_whatsapp_recipients(default_primaries, default_groups)

    filename = os.path.basename(image_path)
    last_response = None
    for recipient in recipients:
        logger.info(f"Sending WhatsApp infographic to {recipient}")
        payload = {
            "number": recipient,
            "mediatype": "image",
            "media": b64_data,
            "caption": caption,
            "fileName": filename
        }
        for attempt in range(2):
            try:
                response = requests.post(url, json=payload, headers=headers, timeout=60)
                logger.info(f"WhatsApp infographic sent to {recipient} (attempt {attempt+1}). Status code: {response.status_code}")
                if response.status_code in [200, 201]:
                    resp_json = response.json()
                    if last_response is None:
                        last_response = resp_json
                    break
                else:
                    logger.error(f"Evolution API Error ({response.status_code}) for {recipient}: {response.text}")
            except Exception as e:
                logger.error(f"Failed to send WhatsApp infographic to {recipient} on attempt {attempt+1}: {e}")
                if attempt == 0:
                    import time
                    time.sleep(2)

    return last_response


def generate_power_report(feeder, target_date, is_today=True):
    """
    Query power status updates and reconstruct the power cycles on the target date.
    Supports real-time (today) format and End of Day (yesterday) format.
    """
    import re
    lagos_tz = pytz.timezone("Africa/Lagos")
    
    start_naive = datetime.combine(target_date, time.min)
    end_naive = datetime.combine(target_date, time.max)
    
    start_dt = lagos_tz.localize(start_naive)
    end_dt = lagos_tz.localize(end_naive)
    
    # Query updates on target date
    with engine.connect() as conn:
        updates_query = text("""
            SELECT status, server_time 
            FROM myapp_powerstatus 
            WHERE feeder_id = :feeder_id AND server_time BETWEEN :start_dt AND :end_dt 
            ORDER BY server_time
        """)
        updates = conn.execute(updates_query, {
            "feeder_id": feeder.id,
            "start_dt": start_dt,
            "end_dt": end_dt
        }).fetchall()
        
        pre_update_query = text("""
            SELECT status, server_time 
            FROM myapp_powerstatus 
            WHERE feeder_id = :feeder_id AND server_time < :start_dt 
            ORDER BY server_time DESC 
            LIMIT 1
        """)
        pre_update = conn.execute(pre_update_query, {
            "feeder_id": feeder.id,
            "start_dt": start_dt
        }).fetchone()
        
    cycles = []
    current_on = None
    
    def make_aware_lagos(dt):
        if dt is None:
            return None
        if dt.tzinfo is None:
            return lagos_tz.localize(dt)
        return dt.astimezone(lagos_tz)

    if pre_update and pre_update[0].upper() == 'ON':
        current_on = make_aware_lagos(start_dt)
        
    for status, server_time in updates:
        status_upper = status.upper()
        server_time_aware = make_aware_lagos(server_time)
        if status_upper == 'ON':
            if current_on is None:
                current_on = server_time_aware
        elif status_upper in ('OFF', 'PARTIAL_OFF'):
            if current_on is not None:
                cycle_duration = server_time_aware - current_on
                # Filter out 0-minute / < 60s transient blips
                if cycle_duration.total_seconds() >= 60:
                    cycles.append((current_on, server_time_aware, False))
                current_on = None
                
    if current_on is not None:
        end_of_cycle = make_aware_lagos(datetime.now(lagos_tz)) if is_today else make_aware_lagos(end_dt)
        cycle_duration = end_of_cycle - current_on
        if is_today or cycle_duration.total_seconds() >= 60:
            cycles.append((current_on, end_of_cycle, True if is_today else False))
        
    # Reconstruct outages (OFF periods) for the day
    outages = []
    if cycles:
        if cycles[0][0] > make_aware_lagos(start_dt):
            outages.append((make_aware_lagos(start_dt), cycles[0][0]))
        for i in range(len(cycles) - 1):
            outages.append((cycles[i][1], cycles[i+1][0]))
        if cycles[-1][1] < make_aware_lagos(end_dt):
            outages.append((cycles[-1][1], make_aware_lagos(end_dt)))
    else:
        outages.append((make_aware_lagos(start_dt), make_aware_lagos(end_dt)))
        
    total_supply = sum((c[1] - c[0] for c in cycles), timedelta())
    
    # ------------------
    # TASK 2: Real-time update format (is_today = True)
    # ------------------
    if is_today:
        # Determine current status and when it started
        current_status = "UNKNOWN"
        current_since = None
        
        with engine.connect() as conn:
            recent_query = text("""
                SELECT status, server_time 
                FROM myapp_powerstatus 
                WHERE feeder_id = :feeder_id 
                ORDER BY server_time DESC 
                LIMIT 50
            """)
            recent_updates = conn.execute(recent_query, {"feeder_id": feeder.id}).fetchall()
            
        if recent_updates:
            current_status = recent_updates[0][0].upper()
            current_since = recent_updates[0][1]
            for status, s_time in recent_updates:
                if status.upper() == current_status:
                    current_since = s_time
                else:
                    break
        elif pre_update:
            current_status = pre_update[0].upper()
            current_since = pre_update[1]
            
        # Determine last outage duration (if currently ON) or last supply duration (if currently OFF)
        last_outage_duration = None
        last_supply_duration = None
        
        if current_status == "ON" and current_since:
            if cycles:
                # Last completed supply ended at cycles[-1][1] if current ON is cycles[-1] and ongoing
                if len(cycles) > 1 and cycles[-1][2]:
                    last_outage_duration = current_since - cycles[-2][1]
                elif not cycles[-1][2]:
                    last_outage_duration = current_since - cycles[-1][1]
                else:
                    last_outage_duration = current_since - make_aware_lagos(start_dt)
            elif pre_update and pre_update[0].upper() in ("OFF", "PARTIAL_OFF"):
                last_outage_duration = current_since - make_aware_lagos(pre_update[1])
            else:
                last_outage_duration = current_since - make_aware_lagos(start_dt)
                
        elif current_status in ("OFF", "PARTIAL_OFF") and current_since:
            if cycles:
                last_completed_cycle = [c for c in cycles if not c[2]]
                if last_completed_cycle:
                    last_supply_duration = last_completed_cycle[-1][1] - last_completed_cycle[-1][0]
                
        status_icon = "🟢" if current_status == "ON" else ("🟡" if current_status == "PARTIAL_OFF" else "🔴")
        since_str = format_time_colon(current_since) if current_since else "N/A"
        
        lines = []
        band_part = f"  | Band {feeder.band}" if getattr(feeder, 'band', None) else ""
        lines.append(f"⚡ *{feeder.name}{band_part}*")
        lines.append(f"{status_icon} *Current Status*: {current_status}  since {since_str}")
        
        if current_status == "ON":
            outage_dur_str = format_last_status_duration(last_outage_duration) if last_outage_duration else "N/A"
            lines.append(f"⏱️ Last outage was {outage_dur_str}")
        else:
            supply_dur_str = format_last_status_duration(last_supply_duration) if last_supply_duration else "N/A"
            lines.append(f"⏱️ Last supply was {supply_dur_str}")
            
        lines.append("")
        lines.append("🔹 Supply Log")
        for item in cycles:
            on_time = item[0]
            off_time = item[1]
            is_ongoing = item[2] if len(item) > 2 else False
            duration = off_time - on_time
            if not is_ongoing and duration.total_seconds() < 60:
                continue
            on_str = format_time_colon(on_time)
            dur_str = format_supply_log_duration(duration)
            if is_ongoing:
                lines.append(f"- Power On: {on_str} → Present | ⏱️ Supply: {dur_str}")
            else:
                off_str = format_time_colon(off_time)
                lines.append(f"- Power On: {on_str} → Power Off: {off_str} | ⏱️ Supply: {dur_str}")
            
        return "\n".join(lines)

    # ------------------
    # TASK 3: End of Day report format (is_today = False)
    # ------------------
    else:
        # Longest Supply
        if cycles:
            longest_supply_cycle = max(cycles, key=lambda c: c[1] - c[0])
            longest_supply_dur = longest_supply_cycle[1] - longest_supply_cycle[0]
            longest_supply_time = format_time_colon(longest_supply_cycle[0])
        else:
            longest_supply_dur = timedelta()
            longest_supply_time = "N/A"
            
        # Longest Outage
        valid_outages = [o for o in outages if o[1] - o[0] > timedelta()]
        if not valid_outages and outages:
            valid_outages = outages
            
        if valid_outages:
            longest_outage_cycle = max(valid_outages, key=lambda o: o[1] - o[0])
            longest_outage_dur = longest_outage_cycle[1] - longest_outage_cycle[0]
            longest_outage_time = format_time_colon(longest_outage_cycle[0])
        else:
            longest_outage_dur = timedelta()
            longest_outage_time = "N/A"
            
        # Average Supply
        if cycles:
            avg_supply_dur = total_supply / len(cycles)
        else:
            avg_supply_dur = timedelta()
            
        # Reliability Score
        reliability_score = int(round((total_supply.total_seconds() / 86400.0) * 100))
        
        # Hashtags
        tags = []
        feeder_clean = re.sub(r'[^a-zA-Z0-9]', '', feeder.name.split()[0])
        if feeder_clean:
            tags.append(f"#{feeder_clean}")
            
        # Get transformer name from DB (via FK feeder_id in myapp_transformer)
        transformer = None
        with engine.connect() as conn:
            t_query = text("SELECT name FROM myapp_transformer WHERE feeder_id = :feeder_id AND is_active = TRUE LIMIT 1")
            t_row = conn.execute(t_query, {"feeder_id": feeder.id}).fetchone()
            if t_row and t_row[0]:
                transformer = t_row[0]
                
        if transformer:
            trans_clean = re.sub(r'[^a-zA-Z0-9]', '', transformer.split()[0])
            if trans_clean and trans_clean not in tags:
                tags.append(f"#{trans_clean}")
        else:
            tags.append("#Ayanngburen")
            
        tags.append("#PowerTracker")
        hashtag_str = " ".join(tags)
        
        day_name = target_date.strftime("%A")
        date_str = target_date.strftime("%d %B %Y")
        
        lines = []
        band_part = f" ( Band {feeder.band} )" if getattr(feeder, 'band', None) else ""
        lines.append("⚡ *Power Supply  Insight -Daily  Report ")
        lines.append(f" {feeder.name} {band_part}")
        lines.append("")
        lines.append(f"📅 *{day_name}*: {date_str}")
        lines.append("")
        lines.append("")
        lines.append("📊 * Supply Snippet *")
        
        total_uptime_str = format_duration_short(total_supply)
        lines.append(f"├ Total Uptime: *{total_uptime_str}*")
        lines.append(f"├ Total Outages: *{len(outages)}*")
        
        longest_supply_str = format_duration_short(longest_supply_dur)
        lines.append(f"├ Longest Supply: *{longest_supply_str}* @ {longest_supply_time}")
        
        longest_outage_str = format_duration_short(longest_outage_dur)
        lines.append(f"├ Longest Outage: *{longest_outage_str}* @ {longest_outage_time}")
        
        avg_supply_str = format_duration_short(avg_supply_dur)
        lines.append(f"└ Avg Supply per Cycle: *{avg_supply_str}*")
        lines.append("")
        
        lines.append(f"📈 *Reliability Score*: *{reliability_score}%* ")
        lines.append(f"[{total_uptime_str} / 24h]")
        lines.append("")
        
        lines.append("🔹 Supply Log")
        for item in cycles:
            on_time = item[0]
            off_time = item[1]
            duration = off_time - on_time
            on_str = format_time_colon(on_time)
            off_str = format_time_colon(off_time)
            dur_str = format_supply_log_duration(duration)
            lines.append(f"- Power On: {on_str} → Power Off: {off_str} | ⏱️ Supply: {dur_str}")
            
        lines.append("")
        lines.append(hashtag_str)
        
        return "\n".join(lines)

@celery_app.task(name="myapp.tasks.send_email_async")
def send_email_async(subject, text_content, html_content, to_emails, from_email=None, tenant_id=None):
    logger.info(f"Attempting to send email to {to_emails} with subject '{subject}', tenant_id: {tenant_id}")
    
    # Default values from environment variables
    smtp_username = os.getenv("GMAIL_USER") or "upwardwave.dignity@gmail.com"
    smtp_password = os.getenv("GMAIL_APP_PASSWORD") or "ybccjzqmxxlalaal"
    smtp_host = os.getenv("EMAIL_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("EMAIL_PORT", 465))
    use_ssl = os.getenv("EMAIL_USE_SSL", "true").lower() == "true"
    
    from_header = from_email or os.getenv("DEFAULT_FROM_EMAIL") or smtp_username
    brand_name = "Vectra Laundry"
    
    if tenant_id:
        try:
            with engine.connect() as conn:
                tenant_query = text("SELECT vectra_email, password, name FROM myapp_tenant WHERE id = :id")
                tenant = conn.execute(tenant_query, {"id": tenant_id}).fetchone()
                if tenant:
                    attr_query = text("SELECT brand_name FROM myapp_tenantattribute WHERE tenant_id = :id")
                    attr = conn.execute(attr_query, {"id": tenant_id}).fetchone()
                    if attr and attr[0]:
                        brand_name = attr[0]
                    
                    from_header = f"{brand_name} <{smtp_username}>"
                    
                    if tenant[0] and tenant[1]:  # custom email credentials
                        logger.info(f"🔧 Using CUSTOM connection parameters for tenant {tenant_id}")
                        smtp_username = tenant[0]
                        smtp_password = tenant[1]
                        from_header = f"{brand_name} <{smtp_username}>"
                else:
                    logger.warning(f"Tenant {tenant_id} not found.")
        except Exception as e:
            logger.error(f"Error retrieving Tenant info from database: {e}", exc_info=True)

    # Send Email via smtplib
    try:
        logger.info(f"📧 Sending as: {from_header} (Auth User: {smtp_username})")
        
        msg = MIMEMultipart()
        msg['Subject'] = subject
        msg['From'] = from_header
        
        if isinstance(to_emails, list):
            msg['To'] = ", ".join(to_emails)
            recipients = to_emails
        else:
            msg['To'] = to_emails
            recipients = [to_emails]
            
        msg.attach(MIMEText(text_content, 'plain'))
        if html_content:
            msg.attach(MIMEText(html_content, 'html'))
            
        if use_ssl:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                server.login(smtp_username, smtp_password)
                server.sendmail(smtp_username, recipients, msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.starttls()
                server.login(smtp_username, smtp_password)
                server.sendmail(smtp_username, recipients, msg.as_string())
                
        logger.info(f"✅ Email sent successfully from: {from_header}")
        return True
    except Exception as e:
        logger.error(f"❌ Failed to send email: {e}", exc_info=True)
        return False

@celery_app.task(name="myapp.tasks.add")
def add(x, y):
    return x + y

@celery_app.task(name="myapp.tasks.send_test_email")
def send_test_email():
    """
    Test task to validate send_email_async via Celery.
    """
    subject = "Celery Validation Test Using Send Test Email Function"
    text_content = "This is a test email sent via Celery using send_email_async."
    html_content = "<p>This is a <b>test email</b> sent via Celery using send_email_async.</p>"
    to_emails = ["ayodelefestusng@gmail.com"]
    return send_email_async(subject, text_content, html_content, to_emails)

@celery_app.task(name="myapp.tasks.send_test_email1")
def send_test_email1():
    return send_email_async(
        subject="Test Email",
        text_content="This is a test email with fallback.",
        html_content=None,
        to_emails=["buyriteautosng@gmail.com"]
    )

@celery_app.task(name="myapp.tasks.send_power_email")
def send_power_email(
    feeder_name,
    status,
    device_time,
    server_time,
    contact_phone=None,
    transformer_name="UNKNOWN_TRANSFORMER",
    peak_a0=0,
    msisdn="UNKNOWN",
    sim_serial="UNKNOWN",
    # Three-phase / PEARL DT extensions
    dt: str = "",
    stat_r=None,
    volt_r: float = 0.0,
    stat_y=None,
    volt_y: float = 0.0,
    stat_b=None,
    volt_b: float = 0.0,
    event_id: str = None,
):
    logger.info(f"Processing real-time power update for Feeder {feeder_name} | status={status} | dt={dt or 'std'} | event_id={event_id}")
    
    is_pearl = (str(dt).upper() == "PEARL")

    # 1. Database Persistence & State Change Detection
    feeder = None
    status_changed = True
    saved_event_id = None
    try:
        from worker.main import save_power_status_update, PowerStatus
        
        # Parse server_time string to datetime object (timezone-aware)
        lagos_tz = pytz.timezone("Africa/Lagos")
        try:
            server_time_dt = datetime.strptime(server_time, "%Y-%m-%d %H:%M:%S.%f")
        except ValueError:
            try:
                server_time_dt = datetime.strptime(server_time, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                server_time_dt = datetime.now(lagos_tz)
        
        if server_time_dt.tzinfo is None:
            server_time_dt = lagos_tz.localize(server_time_dt)

        # Reconfirm & guarantee raw timestamp in payload is posted to DB as server_time if drift < 24 hours
        now_lagos = datetime.now(lagos_tz)
        try:
            raw_ts = float(device_time) if device_time is not None else 0.0
            if raw_ts > 0:
                if raw_ts > 1e11:  # epoch in milliseconds
                    raw_ts /= 1000.0
                payload_dt = datetime.fromtimestamp(raw_ts, tz=lagos_tz)
                drift_seconds = abs((now_lagos - payload_dt).total_seconds())
                if drift_seconds < 24 * 3600:
                    server_time_dt = payload_dt
                    logger.info(
                        f"Adopted raw device timestamp as server_time for DB: {server_time_dt} (drift {drift_seconds:.1f}s < 24h)"
                    )
                else:
                    logger.warning(
                        f"Device timestamp drift ({drift_seconds/3600:.2f}h) exceeds 24-hour threshold. Retaining server arrival time: {server_time_dt}"
                    )
        except Exception as ts_chk_err:
            logger.warning(f"Could not verify device_time drift in worker task: {ts_chk_err}")

        # Construct PowerStatus object
        data = PowerStatus(
            status=status,
            timestamp=int(device_time),
            peak_a0=int(peak_a0),
            feeder_name=feeder_name,
            transformer_code=transformer_name,
            sim_serial=sim_serial if sim_serial != "UNKNOWN" else (contact_phone or "UNKNOWN"),
            contact_phone=contact_phone,
            msisdn=msisdn,
            event_id=event_id,
        )
        
        # Save power status with phase data and check if status actually changed
        feeder_id, status_changed, saved_event_id = save_power_status_update(
            data, server_time_dt,
            dt=dt,
            stat_r=stat_r, volt_r=volt_r,
            stat_y=stat_y, volt_y=volt_y,
            stat_b=stat_b, volt_b=volt_b,
            event_id=event_id,
        )
        
        # Retrieve the updated Feeder details for reporting
        with engine.connect() as conn:
            feeder_query = text("SELECT id, name, registered_phone, band FROM myapp_feeder WHERE id = :id")
            row = conn.execute(feeder_query, {"id": feeder_id}).fetchone()
            if row:
                feeder = FeederObj(row[0], row[1], row[2], row[3])
            else:
                feeder = FeederObj(feeder_id, feeder_name, contact_phone)
                
    except Exception as db_err:
        logger.error(f"Database persistence failed: {db_err}", exc_info=True)
        return

    # Guardrail: If state did not transition, skip notifications and database update was skipped
    if not status_changed:
        logger.info(f"Status for Feeder {feeder_name} unchanged ({status}). Guardrail triggered: DB update skipped. Skipping alerts.")
        return

    # 2. Build the report body
    if feeder is None:
        feeder = FeederObj(0, feeder_name, contact_phone)
        
    try:
        lagos_tz = pytz.timezone("Africa/Lagos")
        today_date = datetime.now(lagos_tz).date()
        body = generate_power_report(feeder, today_date, is_today=True)
    except Exception as e:
        logger.error(f"Error generating power report: {e}", exc_info=True)
        body = f"{feeder_name} status is {status}\nServer time: {server_time}"

    # 2a. For PEARL DT: prepend three-phase voltage table to the WhatsApp message
    if is_pearl and stat_r is not None:
        stat_r_str   = str(stat_r).upper()
        stat_y_str   = str(stat_y).upper()
        stat_b_str   = str(stat_b).upper()
        icon_r = "🟢" if stat_r_str == "ON" else "🔴"
        icon_y = "🟢" if stat_y_str == "ON" else "🔴"
        icon_b = "🟢" if stat_b_str == "ON" else "🔴"

        phase_block = (
            f"⚡ *PEARL DT — Three-Phase Status Update*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{icon_r} *Red Phase*:    {volt_r:.1f}V — *{stat_r_str}*\n"
            f"{icon_y} *Yellow Phase*: {volt_y:.1f}V — *{stat_y_str}*\n"
            f"{icon_b} *Blue Phase*:   {volt_b:.1f}V — *{stat_b_str}*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        )
        body = phase_block + body
        logger.info(f"[PEARL DT] Phase block prepended to WhatsApp message.")

    # 3. Send Email Alert
    try:
        gmail_user = os.getenv("GMAIL_USER") or "upwardwave.dignity@gmail.com"
        gmail_password = os.getenv("GMAIL_APP_PASSWORD") or "ybccjzqmxxlalaal"
        to_email = os.getenv("ALERT_RECIPIENT") or "ayodelefestusng@gmail.com"

        subject = f"ALERT: Grid Power is {status.upper()} - {feeder_name}"
        if is_pearl:
            subject = (
                f"[PEARL DT] R:{stat_r} Y:{stat_y} B:{stat_b} — "
                f"Grid Power {status.upper()} — {feeder_name}"
            )

        msg = MIMEMultipart()
        msg['From'] = gmail_user
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain'))

        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=5) as server:
            server.login(gmail_user, gmail_password)
            server.sendmail(gmail_user, to_email, msg.as_string())
        logger.info(f"Power alert email sent successfully to {to_email} for Feeder {feeder_name}")
    except Exception as e:
        logger.error(f"Failed to send email alert for Feeder {feeder_name}: {e}")

    # 4. Send WhatsApp Alert with Atomic Deduplication
    try:
        phone_to_use = contact_phone or feeder.contact_phone or feeder.name or feeder_name
        if not phone_to_use:
            logger.warning(f"No contact phone or feeder name available to send WhatsApp message for Feeder {feeder_name}")
            return

        should_send = True
        # Check and lock status using SELECT ... FOR UPDATE to prevent duplicate sends across concurrent workers
        if saved_event_id:
            with engine.begin() as conn:
                lock_query = text("""
                    SELECT id, whatsapp_status 
                    FROM myapp_powerstatus 
                    WHERE event_id = :event_id 
                    FOR UPDATE
                """)
                row = conn.execute(lock_query, {"event_id": str(saved_event_id)}).fetchone()
                if row:
                    curr_wp_status = (row[1] or "").lower()
                    if curr_wp_status == "delivered":
                        logger.info(f"WhatsApp alert already delivered for event_id {saved_event_id}. Skipping duplicate send.")
                        should_send = False
                    elif curr_wp_status != "undelivered":
                        logger.info(f"WhatsApp status is '{curr_wp_status}' for event_id {saved_event_id}. Skipping send.")
                        should_send = False
                else:
                    logger.warning(f"No PowerStatus record found for event_id {saved_event_id} during atomic lock check.")

        if should_send:
            wp_res = send_whatsapp_power_message(phone_to_use, body, feeder_id=feeder.id)
            if wp_res is not None and saved_event_id:
                with engine.begin() as conn:
                    update_wp_query = text("""
                        UPDATE myapp_powerstatus 
                        SET whatsapp_status = 'delivered' 
                        WHERE event_id = :event_id
                    """)
                    conn.execute(update_wp_query, {"event_id": str(saved_event_id)})
                logger.info(f"Successfully updated whatsapp_status to 'delivered' for event_id {saved_event_id}")
            elif wp_res is None:
                logger.warning(f"WhatsApp dispatch returned None for event_id {saved_event_id}.")
    except Exception as exc:
        logger.error(f"Failed to send WhatsApp alert: {exc}", exc_info=True)
@celery_app.task(name="myapp.tasks.send_daily_power_updates")
def send_daily_power_updates():
    logger.info("Executing periodic daily power summary updates task")
    
    lagos_tz = pytz.timezone("Africa/Lagos")
    yesterday = (datetime.now(lagos_tz) - timedelta(days=1)).date()
    
    feeders = []
    try:
        with engine.connect() as conn:
            feeders_query = text("SELECT id, name, registered_phone, band FROM myapp_feeder WHERE COALESCE(publication_status, 'publish') = 'publish'")
            rows = conn.execute(feeders_query).fetchall()
            for r in rows:
                feeders.append(FeederObj(r[0], r[1], r[2], r[3]))
    except Exception as e:
        logger.error(f"Error fetching Feeders: {e}", exc_info=True)
        
    if not feeders:
        logger.info("No feeders found in database for daily updates.")
        return
        
    gmail_user = os.getenv("GMAIL_USER") or "upwardwave.dignity@gmail.com"
    gmail_password = os.getenv("GMAIL_APP_PASSWORD") or "ybccjzqmxxlalaal"
    to_email = os.getenv("ALERT_RECIPIENT") or "ayodelefestusng@gmail.com"
    
    for feeder in feeders:
        try:
            body = generate_power_report(feeder, yesterday, is_today=False)
            subject = f"DAILY POWER SUMMARY: {feeder.name} - {yesterday.strftime('%d/%m/%Y')}"
            
            # Send Email
            msg = MIMEMultipart()
            msg['From'] = gmail_user
            msg['To'] = to_email
            msg['Subject'] = subject
            msg.attach(MIMEText(body, 'plain'))
            
            try:
                with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=15) as server:
                    server.login(gmail_user, gmail_password)
                    server.sendmail(gmail_user, to_email, msg.as_string())
                logger.info(f"Daily summary email sent for Feeder {feeder.name}")
            except Exception as e:
                logger.error(f"Failed to send daily summary email for Feeder {feeder.name}: {e}", exc_info=True)
                
            # Send WhatsApp
            phone_to_use = feeder.contact_phone or feeder.name
            if phone_to_use:
                send_whatsapp_power_message(phone_to_use, body, feeder_id=feeder.id)
            else:
                logger.info(f"No contact phone or feeder name available to send daily summary WhatsApp for Feeder {feeder.name}")
                
        except Exception as e:
            logger.error(f"Error generating daily summary report for Feeder {feeder.name}: {e}", exc_info=True)

@celery_app.task(name="myapp.tasks.send_security_alert_email")
def send_security_alert_email(feeder_name, transformer_name, contact_phone, msisdn, server_time):
    logger.warning(
        f"🚨 SECURITY ALERT: Hardware SIM mismatch detected for Feeder: {feeder_name} "
        f"({transformer_name}). Expected contact: {contact_phone}, received SIM: {msisdn} "
        f"at {server_time}."
    )
    
    gmail_user = os.getenv("GMAIL_USER") or "upwardwave.dignity@gmail.com"
    gmail_password = os.getenv("GMAIL_APP_PASSWORD") or "ybccjzqmxxlalaal"
    to_email = os.getenv("ALERT_RECIPIENT") or "ayodelefestusng@gmail.com"

    subject = f"🚨 SECURITY ALERT: SIM Mismatch for {feeder_name}"
    
    body = (
        f"CRITICAL SECURITY ALERT\n"
        f"=======================\n\n"
        f"A hardware SIM card identity mismatch has been detected on the power tracker network.\n\n"
        f"Feeder Name: {feeder_name}\n"
        f"Transformer: {transformer_name}\n"
        f"Designated Contact: {contact_phone}\n"
        f"Active SIM MSISDN: {msisdn}\n"
        f"Detection Server Time: {server_time}\n\n"
        f"Please verify the hardware node immediately to prevent unauthorized access or tampering."
    )

    msg = MIMEMultipart()
    msg['From'] = gmail_user
    msg['To'] = to_email
    msg['Subject'] = subject
    msg.attach(MIMEText(body, 'plain'))

    try:
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=15) as server:
            server.login(gmail_user, gmail_password)
            server.sendmail(gmail_user, to_email, msg.as_string())
        logger.info(f"Security alert email sent successfully to {to_email} for Feeder {feeder_name}")
    except Exception as e:
        logger.error(f"Failed to send security alert email: {e}", exc_info=True)

    phone_to_use = contact_phone
    if phone_to_use:
        send_whatsapp_power_message(phone_to_use, body)
    else:
        logger.warning("No contact phone available to send security alert WhatsApp.")


@celery_app.task(name="myapp.tasks.send_attendance_whatsapp")
def send_attendance_whatsapp(api_url: str, api_key: str, instance: str, phone: str, message: str):
    url = f"{api_url.rstrip('/')}/message/sendText/{instance}"
    headers = {
        "apikey": api_key,
        "Content-Type": "application/json"
    }
    payload = {
        "number": phone,
        "text": message
    }
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=10)
        if response.status_code in [200, 201]:
            logger.info(f"Attendance WhatsApp notification sent to {phone} successfully via Celery.")
        else:
            logger.error(f"Evolution API Error ({response.status_code}): {response.text}")
    except Exception as e:
        logger.error(f"Failed to send attendance WhatsApp notification: {e}", exc_info=True)


@celery_app.task(name="myapp.tasks.get_broker_info")
def get_broker_info():
    """
    Diagnostic task to verify active broker and backend connectivity status.
    """
    import re
    from worker.celery_app import BROKER_TYPE, BROKER_URL, BACKEND_URL
    masked_broker = re.sub(r':([^@:]+)@', ':***@', str(BROKER_URL))
    masked_backend = re.sub(r':([^@:]+)@', ':***@', str(BACKEND_URL))
    return {
        "status": "online",
        "broker_type": BROKER_TYPE,
        "broker": masked_broker,
        "backend": masked_backend,
    }


@celery_app.task(name="myapp.tasks.send_weekly_power_infographics")
def send_weekly_power_infographics():
    """
    Celery Beat periodic task: Runs every Sunday at 12:00 noon (Lagos time).
    Iterates through all feeders in the database, generates the weekly infographic
    and WhatsApp text summary, and dispatches the media to the feeder's
    whatsapp_primary and whatsapp_group.
    """
    logger.info("Executing scheduled weekly power infographics broadcast...")
    feeders = []
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT id, name, band, whatsapp_primary, whatsapp_group FROM myapp_feeder WHERE COALESCE(publication_status, 'publish') = 'publish' ORDER BY id")).fetchall()
            for r in rows:
                feeders.append({"id": r[0], "name": r[1], "band": r[2], "whatsapp_primary": r[3], "whatsapp_group": r[4]})
    except Exception as e:
        logger.error(f"Error fetching feeders for weekly infographic: {e}", exc_info=True)
        return []

    from worker.weekly_dashboard import generate_weekly_power_infographic

    results = []
    for f in feeders:
        f_id = f["id"]
        f_name = f["name"]
        try:
            logger.info(f"Generating weekly infographic for Feeder {f_id} ({f_name})...")
            summary, img_file, metrics = generate_weekly_power_infographic(feeder_id=f_id)
            resp = send_whatsapp_power_media(
                image_path=img_file,
                caption=summary,
                feeder_id=f_id,
                feeder_name=f_name
            )
            results.append({"feeder_id": f_id, "feeder_name": f_name, "status": "sent" if resp else "dispatched"})
        except Exception as exc:
            logger.error(f"Failed to process weekly infographic for Feeder {f_id} ({f_name}): {exc}", exc_info=True)
            results.append({"feeder_id": f_id, "feeder_name": f_name, "status": "error", "error": str(exc)})

    logger.info(f"Weekly power infographics broadcast finished. Results: {results}")
    return results


@celery_app.task(name="myapp.tasks.send_feeder_weekly_infographic")
def send_feeder_weekly_infographic(feeder_id: int, recipient: str = None, target_sunday_str: str = None):
    """
    Ad-hoc / targeted Celery task to generate and send a weekly infographic for a specific feeder.
    Can send to a specific recipient phone or to the feeder's configured WhatsApp groups.
    target_sunday_str format: 'YYYY-MM-DD' (optional).
    """
    from worker.weekly_dashboard import generate_weekly_power_infographic
    from datetime import datetime
    
    target_sunday = None
    if target_sunday_str:
        target_sunday = datetime.strptime(target_sunday_str, "%Y-%m-%d").date()
        
    logger.info(f"Generating weekly infographic for Feeder {feeder_id} (target_sunday={target_sunday})...")
    summary, img_file, metrics = generate_weekly_power_infographic(feeder_id=feeder_id, target_sunday=target_sunday)
    
    recipients_override = [recipient] if recipient else None
    resp = send_whatsapp_power_media(
        image_path=img_file,
        caption=summary,
        number=recipient,
        feeder_id=feeder_id,
        recipients_override=recipients_override
    )
    return {
        "status": "success" if resp else "dispatched",
        "feeder_id": feeder_id,
        "recipient": recipient,
        "image_file": img_file,
        "summary": summary,
        "metrics": metrics
    }

