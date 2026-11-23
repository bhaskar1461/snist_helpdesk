"""Chatbot Issue Templates Definition and Seeding Logic.

Pre-seeded real-world campus issue templates for SNIST Helpdesk.
Enables instant Tier 1 local ticket drafting with 0 Gemini AI calls.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_ISSUE_TEMPLATES: list[dict[str, Any]] = [
    # ── Electrical / Facilities ─────────────────────────────────────────────
    {
        "keywords": "light,lights,tube light,tubelight,bulb,lamp,lighting,flickering light,light not working,lights not working,no light,bulb fused,tube light blink,tube light fused",
        "intent_type": "ticket_draft",
        "department": "Facilities",
        "category_id": 8,
        "default_title": "Light / tube light not working",
        "response_text": "I've drafted an electrical ticket for the lighting issue.",
    },
    {
        "keywords": "fan,ceiling fan,regulator,fan not working,fan not spinning,slow fan,fan noise,noisy fan,fan making sound,fan speed",
        "intent_type": "ticket_draft",
        "department": "Facilities",
        "category_id": 8,
        "default_title": "Ceiling fan not working / regulator faulty",
        "response_text": "I've drafted a ticket for the ceiling fan issue.",
    },
    {
        "keywords": "ac,air conditioner,ac not cooling,ac cooling,ac remote,ac leaking,water leaking from ac,ac dripping,ac not turning on,ac odor,hvac",
        "intent_type": "ticket_draft",
        "department": "Facilities",
        "category_id": 9,
        "default_title": "AC not cooling / water leaking",
        "response_text": "I've drafted an AC maintenance ticket for your room.",
    },
    {
        "keywords": "switchboard,switch,socket,plug,power point,electrical point,short circuit,sparks,switch broken,socket broken,loose socket",
        "intent_type": "ticket_draft",
        "department": "Facilities",
        "category_id": 8,
        "default_title": "Broken switchboard / electrical socket",
        "response_text": "I've drafted an electrical repair ticket.",
    },
    {
        "keywords": "water cooler,drinking water,water dispenser,water tap,tap leaking,no water,water supply,ro plant,water overflow,pipeline leak,washroom tap,water leakage",
        "intent_type": "ticket_draft",
        "department": "Facilities",
        "category_id": 7,
        "default_title": "Water cooler / drinking water issue",
        "response_text": "I've drafted a plumbing / water supply ticket.",
    },
    {
        "keywords": "cleaning,dust,trash,garbage,sweep,classroom cleaning,classroom dirty,washroom dirty,dirty floor,dustbin full,housekeeping,mop",
        "intent_type": "ticket_draft",
        "department": "Facilities",
        "category_id": 11,
        "default_title": "Classroom cleaning / housekeeping required",
        "response_text": "I've drafted a housekeeping / cleaning request.",
    },
    {
        "keywords": "bench,chair,desk,table,broken bench,broken chair,podium,furniture,broken door,window broken,door latch,classroom chair",
        "intent_type": "ticket_draft",
        "department": "Facilities",
        "category_id": 10,
        "default_title": "Broken bench / classroom furniture repair",
        "response_text": "I've drafted a furniture maintenance ticket.",
    },

    # ── ICT / Classroom ─────────────────────────────────────────────────────
    {
        "keywords": "projector,display,screen,projector display,lcd projector,flickering,projector flickering,projector not working,projector bulb,projector remote,projector blank,projector yellow",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 3,
        "default_title": "LCD projector not working / flickering",
        "response_text": "I've drafted an ICT classroom projector ticket.",
    },
    {
        "keywords": "hdmi,vga,cable,converter,projector cable,display cable,hdmi not working,vga pin,hdmi cable missing,no signal projector",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 3,
        "default_title": "HDMI / VGA cable connection fault",
        "response_text": "I've drafted a cable / display connectivity ticket.",
    },
    {
        "keywords": "smartboard,smart board,interactive panel,touch screen,stylus,digital board,smart display",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 3,
        "default_title": "Smartboard display / touch unresponsive",
        "response_text": "I've drafted an interactive panel / smartboard ticket.",
    },
    {
        "keywords": "mic,microphone,speaker,audio,sound,amplifier,collar mic,no sound,podium mic,classroom speaker,sound buzzing,audio screech",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 41,
        "default_title": "Classroom microphone / speaker audio issue",
        "response_text": "I've drafted an audio / classroom speakers ticket.",
    },
    {
        "keywords": "computer,pc,desktop,monitor,cpu,keyboard,mouse,screen black,system not booting,blue screen,bsod,pc slow,keyboard not working,mouse not working",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 2,
        "default_title": "Desktop PC / monitor hardware issue",
        "response_text": "I've drafted a computer hardware support ticket.",
    },
    {
        "keywords": "printer,print,scanner,cartridge,toner,paper jam,printer offline,printer not working,printer streak,empty toner",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 4,
        "default_title": "Printer paper jam / toner replacement",
        "response_text": "I've drafted a printer maintenance ticket.",
    },
    {
        "keywords": "biometric,attendance machine,fingerprint scanner,biometric not working,punch machine,thumb impression,biometric error",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 42,
        "default_title": "Biometric machine error / unrecorded punch",
        "response_text": "I've drafted a biometric attendance device ticket.",
    },

    # ── Network / ERP ───────────────────────────────────────────────────────
    {
        "keywords": "wifi,wi-fi,snist_campus,wifi password,cannot connect wifi,wifi signal,wifi authentication,wifi dropping,wireless internet,connect to wifi",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 1,
        "default_title": "Campus Wi-Fi connectivity issue",
        "response_text": "I've drafted an Internet & Wi-Fi support ticket.",
    },
    {
        "keywords": "internet,lan,ethernet,slow speed,high ping,network cable,no internet,lan port,lan not connecting,network unplugged",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 1,
        "default_title": "LAN port / slow internet issue",
        "response_text": "I've drafted a LAN & Network connectivity ticket.",
    },
    {
        "keywords": "erp,portal,login password,forgot password,erp account,student portal,faculty portal,credentials,reset password,account locked",
        "intent_type": "ticket_draft",
        "department": "SAP",
        "category_id": 6,
        "default_title": "ERP portal login / password reset",
        "response_text": "I've drafted an ERP & Portal Access support ticket.",
    },
    {
        "keywords": "email,sreenidhi email,mail,gmail,google workspace,inbox full,email password,college email,storage quota,mail bouncing",
        "intent_type": "ticket_draft",
        "department": "ICT",
        "category_id": 5,
        "default_title": "Institutional email / Google Workspace issue",
        "response_text": "I've drafted an institutional email / account support ticket.",
    },
]


def seed_issue_templates(db_service, org_id: str = "2000") -> int:
    """Seed or update default campus issue templates into the database. Returns count seeded."""
    count = 0
    if not db_service or not getattr(db_service, "enabled", False):
        return 0

    with db_service.connection() as conn, conn.cursor() as cur:
        for tpl in DEFAULT_ISSUE_TEMPLATES:
            # Check by default_title and org_id
            cur.execute(
                "SELECT id FROM chatbot_issue_templates WHERE default_title = %s AND (org_id = %s OR org_id IS NULL) LIMIT 1",
                (tpl["default_title"], org_id),
            )
            existing = cur.fetchone()
            if not existing:
                cur.execute(
                    """
                    INSERT INTO chatbot_issue_templates
                        (org_id, keywords, intent_type, department, category_id, default_title, response_text, is_active, hit_count)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 0)
                    """,
                    (
                        org_id,
                        tpl["keywords"],
                        tpl["intent_type"],
                        tpl["department"],
                        tpl["category_id"],
                        tpl["default_title"],
                        tpl.get("response_text"),
                    ),
                )
                count += 1
            else:
                # Update keywords and department in case they changed
                cur.execute(
                    """
                    UPDATE chatbot_issue_templates
                    SET keywords = %s, department = %s, category_id = %s, response_text = %s
                    WHERE id = %s
                    """,
                    (tpl["keywords"], tpl["department"], tpl["category_id"], tpl.get("response_text"), existing["id"]),
                )
    log.info("Chatbot issue templates seeded: %d new templates inserted for org %s.", count, org_id)
    return count
