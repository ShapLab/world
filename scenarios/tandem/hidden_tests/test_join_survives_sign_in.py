from tandem import invites, teams
from tandem.store import Store
from tandem.web import App, Request
from tests.test_web import follow_login, make_user


def test_join_survives_sign_in():
    app = App(Store())
    owner = make_user(app, "sam@example.com")
    team = teams.create_team(app.store, "Acme", owner_id=owner.id)
    code = invites.create_invite(app.store, team.id, "bob@example.com", invited_by=owner.id).code
    make_user(app, "bob@example.com")
    resp = app.handle(Request("GET", "/join", query={"invite": code}))
    after = follow_login(app, resp, "bob@example.com")
    assert after.location == f"/join?invite={code}"
