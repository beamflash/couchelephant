"""Settings, People: adding a person, and the accounts database after a failure."""
import sqlite3
import threading

import pytest

from app import auth, paths


def test_add_a_person(client):
    r = client.post("/settings/users", data={"username": "grandma", "password": "longenough1",
                                             "role": "user"}).json()
    assert r["ok"] and r["username"] == "grandma" and r["role"] == "user"
    assert any(u["username"] == "grandma" and u["role"] == "user" for u in auth.list_users())


def test_an_unknown_role_becomes_a_plain_user(client):
    r = client.post("/settings/users", data={"username": "kid", "password": "longenough1",
                                             "role": "owner"}).json()
    assert r["ok"] and r["role"] == "user"


@pytest.mark.parametrize("name,pw,says", [("", "longenough1", "username"),
                                          ("ok", "short", "8 characters")])
def test_a_bad_person_is_refused_and_says_why(client, name, pw, says):
    r = client.post("/settings/users", data={"username": name, "password": pw}).json()
    assert not r["ok"] and says in r["error"]


def test_a_taken_name_leaves_the_database_writable_for_others(client):
    """The failed insert used to hold its write lock on this thread's
    connection, so every other thread got "database is locked"."""
    auth.create_user("twice", "longenough1", "user")
    with pytest.raises(ValueError):
        auth.create_user("twice", "longenough1", "user")
    errors = []

    def other():
        con = sqlite3.connect(paths.auth_db_path(), timeout=1)
        try:
            con.execute("UPDATE users SET role=role")
            con.commit()
        except sqlite3.OperationalError as e:
            errors.append(str(e))
        finally:
            con.close()

    t = threading.Thread(target=other)
    t.start()
    t.join()
    assert errors == []
