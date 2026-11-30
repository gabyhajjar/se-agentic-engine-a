"""Default roles, permissions and the first admin, right after the migrations.

Runs only while app.roles is empty, so later edits in the portal are never undone.
Same content as ops/seed-roles.
"""
import os

import psycopg2

PERMISSIONS = [
    ("analyst", "read", "table:*:read"), ("analyst", "read", "table:*"),
    ("analyst", "read", "dashboard:*:read"), ("analyst", "read", "dashboard:*"),
    ("editor", "read", "table:*:read"), ("editor", "read", "table:*"),
    ("editor", "write", "table:*:write"), ("editor", "write", "table:*"),
    ("editor", "delete", "table:*:delete"), ("editor", "delete", "table:*"),
    ("editor", "read", "dashboard:*:read"), ("editor", "read", "dashboard:*"),
    ("admin", "admin", "*"), ("admin", "read", "table:*:read"),
    ("admin", "write", "table:*:write"), ("admin", "delete", "table:*:delete"),
    ("admin", "create", "dashboard:*:create"), ("admin", "read", "dashboard:*:read"),
]
ROLES = [
    ("analyst", "Read-only access to all tables and dashboards."),
    ("editor", "Read + write + delete access on all tables."),
    ("admin", "Full administrative access to every resource."),
]


def main():
    dsn = (os.environ.get("POSTGRES_DSN_APP_OWNER") or os.environ["POSTGRES_DSN"]).replace("+asyncpg", "")
    email = os.environ.get("SEED_ADMIN_EMAIL") or "ghajjar@cisco.com"
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM app.roles)")
        if cur.fetchone()[0]:
            print("roles already present: nothing seeded")
            return
        cur.executemany("INSERT INTO app.roles (name, description) VALUES (%s, %s)", ROLES)
        cur.executemany(
            "INSERT INTO app.permissions (role_name, action, resource_pattern) VALUES (%s, %s, %s)", PERMISSIONS
        )
        cur.execute("INSERT INTO app.users (webex_email) VALUES (%s) ON CONFLICT (webex_email) DO NOTHING", (email,))
        cur.execute(
            "INSERT INTO app.user_roles (user_id, role_name) "
            "SELECT id, 'admin' FROM app.users WHERE webex_email = %s ON CONFLICT DO NOTHING", (email,),
        )
    print("default roles and the first admin seeded")


if __name__ == "__main__":
    main()
