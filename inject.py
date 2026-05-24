import sqlite3
import uuid

db = sqlite3.connect('data/leads.db')
db.execute(
    "INSERT INTO leads (id, platform, source_url, author, title, content, score, status, drafted_message) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
    (
        str(uuid.uuid4()),
        'reddit',
        'https://reddit.com/r/startups/1234',
        'FounderGuy99',
        'Need a developer for an AI SaaS MVP',
        'I have a budget of $15k and need a fullstack dev to help me build an AI lead gen tool. Anyone available?',
        85.0,
        'drafted',
        "Hey FounderGuy99! I saw your post about needing a fullstack dev for your AI SaaS MVP. I specialize in building exactly that with FastAPI and React. Would love to chat about your budget and timeline. Let me know if you want to hop on a quick call!"
    )
)
db.commit()
db.close()
print("Lead injected successfully!")
