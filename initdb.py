import sqlite3
conn = sqlite3.connect('FinanceTracker.db')
conn.executescript(open('schema.sql').read())
conn.commit()
conn.close()
print("Database initialized successfully.")