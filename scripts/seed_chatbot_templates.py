"""Standalone CLI Seeder for Chatbot Issue Templates."""
import sys
import os

# Ensure app root is on PATH
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app, get_demo_db
from app.data.chatbot_templates import seed_issue_templates

def main():
    app = create_app()
    with app.app_context():
        db = get_demo_db()
        print("Seeding chatbot issue templates for Org 2000...")
        count = seed_issue_templates(db, org_id="2000")
        print(f"Done! {count} templates seeded.")

if __name__ == "__main__":
    main()
