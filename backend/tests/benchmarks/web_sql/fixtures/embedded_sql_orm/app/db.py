def a(cur, t):
    cur.execute("SELECT mail, org_id FROM users WHERE id = %s", (1,))
    cur.execute("SELECT email FROM users")
    cur.execute("SELECT * FROM " + t)
    cur.execute("SELECT x FROM ghost")
    print("delete from the list")
