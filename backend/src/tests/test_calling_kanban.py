import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from src.models import (
    CallingProposal, CallingComment, CallingApproval, CallingInterview,
    CallingSustainment, CallingSettingApart,
    Calling, UserCalling, KanbanUpdate, KanbanStages, Permission, Permissions, Ward,
    User,
)
from src.utils.calling_kanban import (
    get_current_proposal_status,
    is_stake_presidency,
    can_approve_proposal,
    is_high_councilor,
)
from src.utils import DiscordBotHandle
from src.app import app


@pytest.fixture(autouse=True)
def mock_discord_bot(monkeypatch):
    """Ensure app.state.discord_bot is set for all kanban tests.

    The TestClient fixture in conftest does not trigger the lifespan event,
    so app.state.discord_bot is never initialized.  We inject a disabled
    DiscordBotHandle (no env vars → enabled=False → all methods no-op) so
    every endpoint that calls request.app.state.discord_bot can proceed.
    """
    monkeypatch.delenv("SP_APPROVAL_THRESHOLD", raising=False)
    monkeypatch.delenv("HC_APPROVAL_THRESHOLD", raising=False)
    app.state.discord_bot = DiscordBotHandle()


def login_client(client: TestClient, email: str, password: str) -> str:
    r = client.post(
        "/auth/login",
        data={"username": email, "password": password},
    )
    assert r.status_code == 200
    return r.json()["access_token"]


@pytest.fixture(scope="function")
def auth_headers(client: TestClient, admin):
    user, password = admin
    token = login_client(client, user.email, password)
    return {"Authorization": f"Bearer {token}"}


def create_proposal_payload():
    return {
        "fname": "Jane",
        "lname": "Doe",
        "spouse_name": "John Doe",
        "proposed_calling": "Sunday School Teacher",
        "ward_id": 1,
        "is_release": False,
    }


def test_create_calling_proposal_forbidden_without_permission(client: TestClient, userpass):
    user, password = userpass
    token = login_client(client, user.email, password)
    headers = {"Authorization": f"Bearer {token}"}

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=headers)
    assert r.status_code == 403


def test_create_get_list_proposal(client: TestClient, auth_headers, db_session: Session):
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    created = r.json()
    assert created["fname"] == "Jane"
    assert created["lname"] == "Doe"
    assert "id" in created
    proposal_id = created["id"]

    r = client.get("/calling-kanban/proposals", headers=auth_headers)
    assert r.status_code == 200
    proposals = r.json()
    assert any(p["id"] == proposal_id for p in proposals)

    r = client.get(f"/calling-kanban/proposals/{proposal_id}", headers=auth_headers)
    assert r.status_code == 200
    got = r.json()
    assert got["id"] == proposal_id


def test_calling_sustainment_model_and_endpoints(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    proposal_response = client.post(
        "/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers
    )
    assert proposal_response.status_code == 200
    proposal_id = proposal_response.json()["id"]

    reader, _ = create_user()
    db_session.add(reader)
    db_session.commit()
    db_session.refresh(reader)

    sustainment = CallingSustainment(proposal_id=proposal_id, sustained_reader_id=reader.id)
    db_session.add(sustainment)
    db_session.commit()
    db_session.refresh(sustainment)
    assert sustainment.id is not None
    assert sustainment.sustained_date is not None

    response = client.post(
        f"/calling-kanban/proposals/{proposal_id}/sustainment"
        f"?sustained_reader_id={reader.id}",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["proposal_id"] == proposal_id
    assert response.json()["sustained_reader_id"] == reader.id

    response = client.get(
        f"/calling-kanban/proposals/{proposal_id}/sustainment", headers=auth_headers
    )
    assert response.status_code == 200
    assert response.json()["id"] == sustainment.id
    assert response.json()["sustained_reader_id"] == reader.id


def test_calling_setting_apart_model_and_endpoints(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    proposal_response = client.post(
        "/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers
    )
    assert proposal_response.status_code == 200
    proposal_id = proposal_response.json()["id"]

    setter, _ = create_user()
    db_session.add(setter)
    db_session.commit()
    db_session.refresh(setter)

    setting_apart = CallingSettingApart(proposal_id=proposal_id, set_apart_by_id=setter.id)
    db_session.add(setting_apart)
    db_session.commit()
    db_session.refresh(setting_apart)
    assert setting_apart.id is not None
    assert setting_apart.set_apart_date is not None

    response = client.post(
        f"/calling-kanban/proposals/{proposal_id}/setting-apart"
        f"?set_apart_by_id={setter.id}",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["proposal_id"] == proposal_id
    assert response.json()["set_apart_by_id"] == setter.id

    response = client.get(
        f"/calling-kanban/proposals/{proposal_id}/setting-apart", headers=auth_headers
    )
    assert response.status_code == 200
    assert response.json()["id"] == setting_apart.id
    assert response.json()["set_apart_by_id"] == setter.id


def test_update_proposal_and_permissions(client: TestClient, auth_headers, userpass, db_session: Session):
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal = r.json()
    proposal_id = proposal["id"]

    # patch the payload to send via update
    proposal_update = proposal.copy()
    proposal_update["fname"] = "UpdatedJane"
    proposal_update["lname"] = "UpdatedDoe"

    r = client.put(f"/calling-kanban/proposals/{proposal_id}", json=proposal_update, headers=auth_headers)
    assert r.status_code == 200
    updated = r.json()
    assert updated["fname"] == "UpdatedJane"
    assert updated["lname"] == "UpdatedDoe"
    assert updated["updated_at"] != proposal["updated_at"]

    # a nonauthorized user should not be able to update an existing proposal
    unauthorized_user, unauthorized_password = userpass
    unauthorized_token = login_client(client, unauthorized_user.email, unauthorized_password)
    unauthorized_headers = {"Authorization": f"Bearer {unauthorized_token}"}

    r = client.put(f"/calling-kanban/proposals/{proposal_id}", json=proposal_update, headers=unauthorized_headers)
    assert r.status_code == 403

    # A user with MANAGE_CALLING_PROPOSALS (but NOT SUBMIT_CALLING_PROPOSALS) must
    # also be able to update the proposal. This guards against the regression where
    # the endpoint required SUBMIT permission at the outer CallingUser guard, which
    # blocked managers who only held the MANAGE permission.
    manager_user, manager_password = userpass
    manager_perm = Permissions(
        foreign_id=str(manager_user.id),
        is_calling=False,
        scopes=int(Permission.MANAGE_CALLING_PROPOSALS),  # MANAGE only, not SUBMIT
    )
    db_session.add(manager_perm)
    db_session.commit()

    manager_token = login_client(client, manager_user.email, manager_password)
    manager_headers = {"Authorization": f"Bearer {manager_token}"}

    proposal_update["fname"] = "ManagedJane"
    r = client.put(f"/calling-kanban/proposals/{proposal_id}", json=proposal_update, headers=manager_headers)
    assert r.status_code == 200, f"Manager with MANAGE_CALLING_PROPOSALS should be able to update: {r.text}"
    assert r.json()["fname"] == "ManagedJane"

    # cleanup the permission row added above
    db_session.delete(manager_perm)
    db_session.commit()


def test_comment_crud(client: TestClient, auth_headers):
    # create proposal
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # add comment
    comment_payload = {"comment_text": "This is a test comment."}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/comments", json=comment_payload, headers=auth_headers)
    assert r.status_code == 200
    comment = r.json()
    assert comment["comment_text"] == "This is a test comment."
    comment_id = comment["id"]

    # get comments
    r = client.get(f"/calling-kanban/proposals/{proposal_id}/comments", headers=auth_headers)
    assert r.status_code == 200
    comments = r.json()
    assert any(c["id"] == comment_id for c in comments)

    # edit comment
    edit_payload = {"comment_text": "Edited comment text."}
    r = client.put(f"/calling-kanban/proposals/{proposal_id}/comments/{comment_id}", json=edit_payload, headers=auth_headers)
    assert r.status_code == 200
    edited = r.json()
    assert edited["comment_text"] == "Edited comment text."

    # delete comment
    r = client.delete(f"/calling-kanban/proposals/{proposal_id}/comments/{comment_id}", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["detail"] == "Comment deleted successfully"

    # get comments again
    r = client.get(f"/calling-kanban/proposals/{proposal_id}/comments", headers=auth_headers)
    assert r.status_code == 200
    comments = r.json()
    assert not any(c["id"] == comment_id for c in comments)

def test_kanban_flow_call(
        client: TestClient,
        auth_headers,
        db_session: Session,
        create_user):
    # Create stake president
    stake_president, sp_pass = create_user()
    db_session.add(stake_president)
    db_session.commit()
    db_session.refresh(stake_president)

    # Assign stake president calling
    sp_calling = db_session.exec(select(Calling).where(Calling.name == "Stake President")).first()
    assert sp_calling is not None, "Stake President calling must exist in the database for this test"
    
    sp_usercalling = UserCalling(user_id=stake_president.id, calling_id=sp_calling.id, slot_number=1)
    db_session.add(sp_usercalling)
    db_session.commit()

    # Create first councilor
    first_councilor, fc_pass = create_user()
    db_session.add(first_councilor)
    db_session.commit()
    db_session.refresh(first_councilor)

    # Assign first councilor calling
    fc_calling = db_session.exec(select(Calling).where(Calling.name == "Stake First Counselor")).first()
    assert fc_calling is not None, "Stake First Counselor calling must exist in the database for this test"
    
    fc_usercalling = UserCalling(user_id=first_councilor.id, calling_id=fc_calling.id, slot_number=1)
    db_session.add(fc_usercalling)
    db_session.commit()

    # Create a second counselor; all three stake presidency votes are required.
    second_counselor, sc_pass = create_user()
    db_session.add(second_counselor)
    db_session.commit()
    db_session.refresh(second_counselor)

    sc_calling = db_session.exec(select(Calling).where(Calling.name == "Stake Second Counselor")).first()
    assert sc_calling is not None, "Stake Second Counselor calling must exist in the database for this test"
    db_session.add(UserCalling(user_id=second_counselor.id, calling_id=sc_calling.id, slot_number=1))
    db_session.commit()

    # Create high councilors
    hc_calling = db_session.exec(select(Calling).where(Calling.name == "High Councilor")).first()
    assert hc_calling is not None, "High Councilor calling must exist in the database for this test"
    hc_users = []
    for i in range(3):
        hc_user, hc_pass = create_user()
        db_session.add(hc_user)
        db_session.commit()
        db_session.refresh(hc_user)
        hc_users.append((hc_user, hc_pass))

        hc_usercalling = UserCalling(user_id=hc_user.id, calling_id=hc_calling.id, slot_number=i+1)
        db_session.add(hc_usercalling)
        db_session.commit()

    # Create proposal
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal = r.json()
    proposal_id = proposal["id"]

    # Check initial stage is SP_APPROVAL
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.SP_APPROVAL

    # Two approvals are not enough; the default threshold is 3.
    sp_headers = {"Authorization": f"Bearer {login_client(client, stake_president.email, sp_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    assert r.status_code == 200

    fc_headers = {"Authorization": f"Bearer {login_client(client, first_councilor.email, fc_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=fc_headers)
    assert r.status_code == 200

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.SP_APPROVAL

    sc_headers = {"Authorization": f"Bearer {login_client(client, second_counselor.email, sc_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sc_headers)
    assert r.status_code == 200

    # Should now be at HC_APPROVAL
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.HC_APPROVAL

    # HC Approvals - need at least 3
    for hc_user, hc_pass in hc_users:
        hc_headers = {"Authorization": f"Bearer {login_client(client, hc_user.email, hc_pass)}"}
        r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=hc_headers)
        assert r.status_code == 200

    # Should now be at INTERVIEW
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.INTERVIEW

    # Schedule interview
    interviewer_id = stake_president.id  # Use stake president as interviewer
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/interview?interviewer_id={interviewer_id}", headers=auth_headers)
    assert r.status_code == 200

    # Complete interview
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/interview/complete", headers=auth_headers)
    assert r.status_code == 200

    # Should now be at SUSTAIN
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.SUSTAIN

    # Sustain
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/sustain", headers=auth_headers)
    assert r.status_code == 200

    # Should now be at SET_APART
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.SET_APART

    # Set apart
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/set-apart", headers=auth_headers)
    assert r.status_code == 200

    # Should now be at LCR_UPDATE
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.LCR_UPDATE

    # LCR update
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/lcr", headers=auth_headers)
    assert r.status_code == 200

    # Should now be at DONE
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.DONE


def test_advance_from_stage_precondition(client: TestClient, auth_headers, userpass, db_session: Session):
    """from_stage precondition: match succeeds, mismatch returns 409, omitting skips check."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # Correct from_stage (SP_APPROVAL = 0) — should advance
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance?from_stage=0", headers=auth_headers)
    assert r.status_code == 200
    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.HC_APPROVAL

    # Stale from_stage (still 0, but proposal is now at HC_APPROVAL = 1) — should 409
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance?from_stage=0", headers=auth_headers)
    assert r.status_code == 409

    # No from_stage — bypasses precondition check, advances freely
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)
    assert r.status_code == 200
    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.INTERVIEW

    # 403 without permission
    user, password = userpass
    token_no_perm = login_client(client, user.email, password)
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance",
                    headers={"Authorization": f"Bearer {token_no_perm}"})
    assert r.status_code == 403


def test_revert_proposal(client: TestClient, auth_headers, userpass, db_session: Session, create_user):
    """Revert moves a proposal back one stage and correctly resets interview state."""
    # Create proposal (starts at SP_APPROVAL)
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # Force-advance to HC_APPROVAL
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)
    assert r.status_code == 200

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.HC_APPROVAL

    # Revert back to SP_APPROVAL
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 200

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.SP_APPROVAL

    # Cannot revert a new calling below SP_APPROVAL
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 400

    # Force-advance to INTERVIEW and verify CallingInterview is created/reset
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)  # → HC_APPROVAL
    assert r.status_code == 200
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)  # → INTERVIEW
    assert r.status_code == 200

    # Set an interviewer so we can verify it gets cleared on revert
    sp, sp_pass = create_user()
    db_session.add(sp)
    db_session.commit()
    db_session.refresh(sp)
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/interview?interviewer_id={sp.id}", headers=auth_headers)
    assert r.status_code == 200

    # Revert to HC_APPROVAL — must reset CallingInterview
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.HC_APPROVAL

    interview = db_session.exec(
        select(CallingInterview).where(CallingInterview.proposal_id == proposal_id)
    ).first()
    assert interview is not None
    assert interview.interviewer_id is None
    assert interview.interview_date is None


def test_revert_proposal_permission_and_terminal(client: TestClient, auth_headers, userpass, db_session: Session):
    """Revert returns 403 without MANAGE_CALLING_PROPOSALS and 400 on DONE proposals."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # 403 without permission
    user, password = userpass
    token = login_client(client, user.email, password)
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert",
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403

    # Advance all the way to DONE
    for _ in range(6):
        client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.DONE

    # 400 on DONE
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 400


def test_revert_re_advances_when_interval_votes_meet_threshold(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """After a revert, patching an approval can re-advance if prior-interval votes meet threshold.

    Under interval-based vote scoping, votes from all intervals the proposal occupied a
    stage are counted together. After reverting SP→HC→SP:
      - FC's and SC's original approvals (interval 1) still count
      - Patching SP's approval updates its created_at to now (interval 2) and it also counts

    The three approvals meet the default SP_APPROVAL_THRESHOLD (3), so the proposal
    auto-advances back to HC_APPROVAL. This is the correct behavior: if enough legitimate
    votes exist across all intervals, the business rule is satisfied.
    """
    # Set up stake presidency
    sp, sp_pass = create_user()
    fc, fc_pass = create_user()
    sc, sc_pass = create_user()
    for u in (sp, fc, sc):
        db_session.add(u)
    db_session.commit()
    for u in (sp, fc, sc):
        db_session.refresh(u)

    sp_calling = db_session.exec(select(Calling).where(Calling.name == "Stake President")).first()
    fc_calling = db_session.exec(select(Calling).where(Calling.name == "Stake First Counselor")).first()
    sc_calling = db_session.exec(select(Calling).where(Calling.name == "Stake Second Counselor")).first()
    db_session.add(UserCalling(user_id=sp.id, calling_id=sp_calling.id, slot_number=1))
    db_session.add(UserCalling(user_id=fc.id, calling_id=fc_calling.id, slot_number=1))
    db_session.add(UserCalling(user_id=sc.id, calling_id=sc_calling.id, slot_number=1))
    db_session.commit()

    # Create proposal and collect 3 SP approvals → auto-advances to HC_APPROVAL
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    proposal_id = r.json()["id"]

    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    fc_headers = {"Authorization": f"Bearer {login_client(client, fc.email, fc_pass)}"}
    sc_headers = {"Authorization": f"Bearer {login_client(client, sc.email, sc_pass)}"}
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=fc_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sc_headers)

    db_session.expire_all()
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.HC_APPROVAL

    # Revert back to SP_APPROVAL
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.SP_APPROVAL

    # Patching SP's approval refreshes its created_at to now (falls in interval 2);
    # FC's original vote remains in interval 1. Both count → threshold met → re-advance.
    r = client.patch(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    assert r.status_code == 200

    db_session.expire_all()
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.HC_APPROVAL, (
        "Combined interval votes (FC interval 1 + SP interval 2) meet the threshold "
        "and must cause an automatic re-advance to HC_APPROVAL"
    )


def test_revert_release_cannot_go_below_interview(client: TestClient, auth_headers, db_session: Session):
    """A release proposal cannot be reverted below INTERVIEW (its initial stage)."""
    payload = {**create_proposal_payload(), "is_release": True}
    r = client.post("/calling-kanban/proposals", json=payload, headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.INTERVIEW

    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 400


def test_revert_sustain_to_interview_resets_interview(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """Reverting from SUSTAIN to INTERVIEW clears the CallingInterview record."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # Advance to INTERVIEW
    client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)  # → HC_APPROVAL
    client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)  # → INTERVIEW

    # Schedule and complete the interview so the proposal reaches SUSTAIN
    interviewer, _ = create_user()
    db_session.add(interviewer)
    db_session.commit()
    db_session.refresh(interviewer)

    r = client.post(
        f"/calling-kanban/proposals/{proposal_id}/interview?interviewer_id={interviewer.id}",
        headers=auth_headers,
    )
    assert r.status_code == 200

    r = client.post(
        f"/calling-kanban/proposals/{proposal_id}/interview/complete",
        headers=auth_headers,
    )
    assert r.status_code == 200

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.SUSTAIN
    )

    # Revert from SUSTAIN → INTERVIEW
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.INTERVIEW
    )

    interview = db_session.exec(
        select(CallingInterview).where(CallingInterview.proposal_id == proposal_id)
    ).first()
    assert interview is not None
    assert interview.interviewer_id is None
    assert interview.interview_date is None


def test_kanban_flow_release_call(
        client: TestClient,
        auth_headers,
        db_session: Session,
        create_user):
    # Create a release proposal
    payload = create_proposal_payload()
    payload["is_release"] = True

    r = client.post("/calling-kanban/proposals", json=payload, headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # Release proposals start at INTERVIEW
    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.INTERVIEW

    # Ensure a CallingInterview row exists for the proposal (route will now create if missing, but we assert stage correctness first)
    interview = db_session.exec(select(CallingInterview).where(CallingInterview.proposal_id == proposal_id)).first()
    assert interview is not None, "CallingInterview row should be automatically created for release proposal upon creation if it does not exist"

    # Setup an interviewer user
    stake_president, sp_pass = create_user()
    db_session.add(stake_president)
    db_session.commit()
    db_session.refresh(stake_president)

    # Assign a known calling, not required for this endpoint but keeps domain logic consistent
    sp_calling = db_session.exec(select(Calling).where(Calling.name == "Stake President")).first()
    assert sp_calling is not None
    db_session.add(UserCalling(user_id=stake_president.id, calling_id=sp_calling.id, slot_number=1))
    db_session.commit()

    # Schedule and complete interview
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/interview?interviewer_id={stake_president.id}", headers=auth_headers)
    assert r.status_code == 200

    r = client.post(f"/calling-kanban/proposals/{proposal_id}/interview/complete", headers=auth_headers)
    assert r.status_code == 200

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.SUSTAIN

    # Continue through remaining manual kanban states
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/sustain", headers=auth_headers)
    assert r.status_code == 200

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.LCR_UPDATE

    r = client.post(f"/calling-kanban/proposals/{proposal_id}/lcr", headers=auth_headers)
    assert r.status_code == 200

    current_stage = get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
    assert current_stage == KanbanStages.DONE


# ---------------------------------------------------------------------------
# Stage-scoped approval count tests (board endpoint)
# ---------------------------------------------------------------------------

def _setup_sp_users(db_session, create_user):
    """Create stake presidency users and return their credentials in calling order."""
    sp, sp_pass = create_user()
    fc, fc_pass = create_user()
    sc, sc_pass = create_user()
    for u in (sp, fc, sc):
        db_session.add(u)
    db_session.commit()
    for u in (sp, fc, sc):
        db_session.refresh(u)

    sp_calling = db_session.exec(select(Calling).where(Calling.name == "Stake President")).first()
    fc_calling = db_session.exec(select(Calling).where(Calling.name == "Stake First Counselor")).first()
    sc_calling = db_session.exec(select(Calling).where(Calling.name == "Stake Second Counselor")).first()
    db_session.add(UserCalling(user_id=sp.id, calling_id=sp_calling.id, slot_number=1))
    db_session.add(UserCalling(user_id=fc.id, calling_id=fc_calling.id, slot_number=1))
    db_session.add(UserCalling(user_id=sc.id, calling_id=sc_calling.id, slot_number=1))
    db_session.commit()
    db_session.refresh(sp)
    db_session.refresh(fc)
    db_session.refresh(sc)
    return (sp, sp_pass), (fc, fc_pass), (sc, sc_pass)


def test_board_baseline_sp_approval_count(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """Proposal at SP_APPROVAL with 1 SP vote → board['0'] returns stage_approval_count=1.

    Also asserts that the requesting user (admin, who did not vote) sees current_stage_vote=None.
    """
    (sp, sp_pass), _, _ = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # One SP vote is below the default threshold of 3.
    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.SP_APPROVAL

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board = r.json()

    sp_approval_column = board.get("0", [])
    matching = [p for p in sp_approval_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['0']"
    assert matching[0]["stage_approval_count"] == 1
    assert matching[0]["current_stage_vote"] is None


def test_board_count_resets_after_sp_to_hc_advance(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """3 SP approvals auto-advance to HC_APPROVAL → board['1'] returns stage_approval_count=0."""
    (sp, sp_pass), (fc, fc_pass), (sc, sc_pass) = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    fc_headers = {"Authorization": f"Bearer {login_client(client, fc.email, fc_pass)}"}
    sc_headers = {"Authorization": f"Bearer {login_client(client, sc.email, sc_pass)}"}

    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=fc_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sc_headers)

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.HC_APPROVAL

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board = r.json()

    # Must NOT appear in SP_APPROVAL column
    sp_column = board.get("0", [])
    assert not any(p["id"] == proposal_id for p in sp_column), "Proposal should have advanced out of SP_APPROVAL"

    # Must appear in HC_APPROVAL column with zero HC votes yet
    hc_column = board.get("1", [])
    matching = [p for p in hc_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['1']"
    assert matching[0]["stage_approval_count"] == 0


def test_board_hc_vote_increments_count(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """1 HC vote after advancing to HC_APPROVAL → board['1'] returns stage_approval_count=1."""
    (sp, sp_pass), (fc, fc_pass), (sc, sc_pass) = _setup_sp_users(db_session, create_user)

    hc_calling = db_session.exec(select(Calling).where(Calling.name == "High Councilor")).first()
    hc_user, hc_pass = create_user()
    db_session.add(hc_user)
    db_session.commit()
    db_session.refresh(hc_user)
    db_session.add(UserCalling(user_id=hc_user.id, calling_id=hc_calling.id, slot_number=1))
    db_session.commit()
    db_session.refresh(hc_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    fc_headers = {"Authorization": f"Bearer {login_client(client, fc.email, fc_pass)}"}
    sc_headers = {"Authorization": f"Bearer {login_client(client, sc.email, sc_pass)}"}
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=fc_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sc_headers)

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.HC_APPROVAL

    # One HC vote — threshold is 3 so proposal stays at HC_APPROVAL
    hc_headers = {"Authorization": f"Bearer {login_client(client, hc_user.email, hc_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=hc_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.HC_APPROVAL

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board = r.json()

    hc_column = board.get("1", [])
    matching = [p for p in hc_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['1']"
    assert matching[0]["stage_approval_count"] == 1


def test_board_revert_preserves_prior_interval_counts(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """Revert back to SP after only 1 SP vote → board['0'] still shows stage_approval_count=1.

    Under interval-based scoping, all votes from any interval the proposal occupied
    a stage are counted. This test uses a single SP vote (below threshold) to avoid
    auto-advance, then manually force-advances and reverts. The single SP vote from
    interval 1 must still appear in the count after the revert opens interval 2.
    """
    (sp, sp_pass), _, _ = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}

    # One SP vote is below the default threshold of 3, so we force-advance manually.
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.SP_APPROVAL

    # Force-advance to HC_APPROVAL (closes the first SP interval)
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance?from_stage=0", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.HC_APPROVAL

    # Admin reverts to SP_APPROVAL (opens a second SP interval)
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.SP_APPROVAL

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board = r.json()

    sp_column = board.get("0", [])
    matching = [p for p in sp_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['0'] after revert"
    # SP's vote from interval 1 is preserved — still counted after the revert
    assert matching[0]["stage_approval_count"] == 1, (
        f"Vote from first SP interval must persist through revert; "
        f"got {matching[0]['stage_approval_count']}"
    )


def test_board_denial_count_persists_across_revert(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """Denial cast before a revert persists in the stage_denial_count after revert.

    Under interval-based vote scoping, a vote made in any prior interval the proposal
    occupied the stage is still counted. Force-advancing and reverting back to SP_APPROVAL
    opens a new interval but leaves the first interval — and FC's denial recorded in it —
    intact in the count.
    """
    (sp, sp_pass), (fc, fc_pass), _ = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    fc_headers = {"Authorization": f"Bearer {login_client(client, fc.email, fc_pass)}"}

    # SP votes approved, FC votes denied → both in first SP interval
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=false", headers=fc_headers)

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board_before = r.json()
    sp_col_before = board_before.get("0", [])
    before_match = [p for p in sp_col_before if p["id"] == proposal_id]
    assert before_match, "Proposal should be in SP_APPROVAL before revert"
    assert before_match[0]["stage_denial_count"] == 1

    # Force-advance to HC_APPROVAL (closes the first SP interval), then revert to SP_APPROVAL
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/advance?from_stage=0", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.HC_APPROVAL

    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.SP_APPROVAL

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board_after = r.json()
    sp_col_after = board_after.get("0", [])
    after_match = [p for p in sp_col_after if p["id"] == proposal_id]
    assert after_match, "Proposal should be back in SP_APPROVAL after revert"
    # FC's denial from the first SP interval is preserved — still counts after the revert
    assert after_match[0]["stage_denial_count"] == 1, (
        f"Denial from first SP interval must persist through revert; got {after_match[0]['stage_denial_count']}"
    )


def test_board_bishop_scoped_sees_correct_stage_count(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """Bishop sees only their ward's proposals; stage_approval_count is stage-scoped for those proposals."""
    (sp, sp_pass), _, _ = _setup_sp_users(db_session, create_user)

    # Create and assign bishop
    bishop_user, bishop_pass = create_user()
    db_session.add(bishop_user)
    db_session.commit()
    db_session.refresh(bishop_user)

    bishop_calling = db_session.exec(select(Calling).where(Calling.name == "Bishop")).first()
    assert bishop_calling is not None, "Bishop calling must exist"
    bishop_usercalling = UserCalling(user_id=bishop_user.id, calling_id=bishop_calling.id, slot_number=1)
    db_session.add(bishop_usercalling)
    db_session.commit()
    db_session.refresh(bishop_usercalling)

    # Assign bishop to ward 1 (always exists from load_wards in conftest)
    ward = db_session.get(Ward, 1)
    assert ward is not None, "Ward 1 must exist"
    ward.bishop_id = bishop_usercalling.id
    db_session.add(ward)
    db_session.commit()

    # Create a proposal for ward 1
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # One SP vote (no auto-advance)
    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session) == KanbanStages.SP_APPROVAL

    # Create a proposal for a different ward — bishop should NOT see this
    r = client.post("/calling-kanban/proposals", json={**create_proposal_payload(), "ward_id": 2}, headers=auth_headers)
    assert r.status_code == 200
    other_ward_proposal_id = r.json()["id"]

    # Bishop calls the board
    bishop_headers = {"Authorization": f"Bearer {login_client(client, bishop_user.email, bishop_pass)}"}
    r = client.get("/calling-kanban/board", headers=bishop_headers)
    assert r.status_code == 200
    board = r.json()

    sp_column = board.get("0", [])
    matching = [p for p in sp_column if p["id"] == proposal_id]
    assert matching, f"Bishop should see proposal {proposal_id} in board['0']"
    assert matching[0]["stage_approval_count"] == 1, (
        f"Expected stage_approval_count=1 for bishop-scoped view; got {matching[0]['stage_approval_count']}"
    )

    # Bishop must not see proposals from other wards
    all_board_proposals = [p for stage_proposals in board.values() for p in stage_proposals]
    assert not any(p["id"] == other_ward_proposal_id for p in all_board_proposals), (
        "Bishop should not see proposals from other wards"
    )


# ---------------------------------------------------------------------------
# Hard-delete proposal tests
# ---------------------------------------------------------------------------

def test_delete_proposal_success(client: TestClient, auth_headers, db_session: Session):
    """DELETE /calling-kanban/proposals/{id} removes the proposal and all child rows."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    me = client.get("/auth/me", headers=auth_headers)
    assert me.status_code == 200
    admin_id = me.json()["id"]

    comment = CallingComment(
        proposal_id=proposal_id,
        commenter_id=admin_id,
        comment_text="seed comment",
    )
    approval = CallingApproval(
        proposal_id=proposal_id,
        approver_id=admin_id,
        approved=True,
    )
    db_session.add(comment)
    db_session.add(approval)
    db_session.commit()

    r = client.delete(f"/calling-kanban/proposals/{proposal_id}", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["detail"] == "Proposal deleted"

    db_session.expire_all()

    assert db_session.get(CallingProposal, proposal_id) is None

    remaining_comments = db_session.exec(
        select(CallingComment).where(CallingComment.proposal_id == proposal_id)
    ).all()
    assert remaining_comments == []

    remaining_approvals = db_session.exec(
        select(CallingApproval).where(CallingApproval.proposal_id == proposal_id)
    ).all()
    assert remaining_approvals == []

    remaining_updates = db_session.exec(
        select(KanbanUpdate).where(KanbanUpdate.proposal_id == proposal_id)
    ).all()
    assert remaining_updates == []


def test_delete_proposal_blocked_at_done(client: TestClient, auth_headers, db_session: Session):
    """DELETE returns 409 when the proposal's current stage is DONE."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # Force-advance through all 6 stages to reach DONE
    for _ in range(6):
        client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.DONE
    )

    r = client.delete(f"/calling-kanban/proposals/{proposal_id}", headers=auth_headers)
    assert r.status_code == 409


def test_delete_proposal_already_deleted(client: TestClient, auth_headers):
    """Second DELETE on the same proposal returns 404."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    r = client.delete(f"/calling-kanban/proposals/{proposal_id}", headers=auth_headers)
    assert r.status_code == 200

    r = client.delete(f"/calling-kanban/proposals/{proposal_id}", headers=auth_headers)
    assert r.status_code == 404


def test_delete_proposal_forbidden_without_manage_permission(
    client: TestClient, auth_headers, userpass
):
    """DELETE returns 403 for a user without MANAGE_CALLING_PROPOSALS."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    user, password = userpass
    token = login_client(client, user.email, password)
    r = client.delete(
        f"/calling-kanban/proposals/{proposal_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403


def test_board_includes_done_stage(client: TestClient, auth_headers, db_session: Session):
    """GET /calling-kanban/board includes stage '6' (DONE) and lists proposals that have reached it."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    for _ in range(6):
        client.post(f"/calling-kanban/proposals/{proposal_id}/advance", headers=auth_headers)

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.DONE
    )

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board = r.json()

    assert "6" in board, "Board must contain a '6' (DONE) key"
    done_ids = [p["id"] for p in board["6"]]
    assert proposal_id in done_ids, f"Proposal {proposal_id} must appear in board['6']"


# ---------------------------------------------------------------------------
# current_stage_vote field tests
# ---------------------------------------------------------------------------


def test_board_current_stage_vote_none_for_fresh_proposal(
    client: TestClient, auth_headers, db_session: Session
):
    """A brand-new proposal has no votes yet; current_stage_vote must be None for the requesting user."""
    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board = r.json()

    sp_column = board.get("0", [])
    matching = [p for p in sp_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['0']"
    assert matching[0]["current_stage_vote"] is None, (
        "Fresh proposal with no votes must return current_stage_vote=null"
    )


def test_board_current_stage_vote_true_after_user_approves(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """After voting approve on a proposal, the voter's board fetch shows current_stage_vote=True."""
    (sp, sp_pass), _, _ = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # One SP approval is below the default threshold of 3.
    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.SP_APPROVAL
    )

    # Fetch board AS the voter (sp_headers)
    r = client.get("/calling-kanban/board", headers=sp_headers)
    assert r.status_code == 200
    board = r.json()

    sp_column = board.get("0", [])
    matching = [p for p in sp_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['0'] for voter"
    assert matching[0]["current_stage_vote"] is True, (
        f"Voter should see current_stage_vote=True; got {matching[0]['current_stage_vote']}"
    )


def test_board_current_stage_vote_false_after_user_denies(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """After voting deny on a proposal, the voter's board fetch shows current_stage_vote=False."""
    (sp, sp_pass), _, _ = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # One SP denial is below the default threshold of 3.
    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=false", headers=sp_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.SP_APPROVAL
    )

    # Fetch board AS the voter (sp_headers)
    r = client.get("/calling-kanban/board", headers=sp_headers)
    assert r.status_code == 200
    board = r.json()

    sp_column = board.get("0", [])
    matching = [p for p in sp_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['0'] for denier"
    assert matching[0]["current_stage_vote"] is False, (
        f"Denier should see current_stage_vote=False; got {matching[0]['current_stage_vote']}"
    )


def test_board_current_stage_vote_scoped_per_user(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """Voter sees current_stage_vote=True for same proposal that a non-voter sees as None."""
    (sp, sp_pass), _, _ = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # One SP approval is below the default threshold of 3.
    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.SP_APPROVAL
    )

    # Fetch board AS the voter → should see True
    r = client.get("/calling-kanban/board", headers=sp_headers)
    assert r.status_code == 200
    board_voter = r.json()
    sp_column_voter = board_voter.get("0", [])
    matching_voter = [p for p in sp_column_voter if p["id"] == proposal_id]
    assert matching_voter, f"Proposal {proposal_id} not found in voter board['0']"
    assert matching_voter[0]["current_stage_vote"] is True, (
        f"Voter should see current_stage_vote=True; got {matching_voter[0]['current_stage_vote']}"
    )

    # Fetch board AS a non-voter (admin, auth_headers) → should see None
    r = client.get("/calling-kanban/board", headers=auth_headers)
    assert r.status_code == 200
    board_nonvoter = r.json()
    sp_column_nonvoter = board_nonvoter.get("0", [])
    matching_nonvoter = [p for p in sp_column_nonvoter if p["id"] == proposal_id]
    assert matching_nonvoter, f"Proposal {proposal_id} not found in non-voter board['0']"
    assert matching_nonvoter[0]["current_stage_vote"] is None, (
        f"Non-voter should see current_stage_vote=None; got {matching_nonvoter[0]['current_stage_vote']}"
    )


def test_board_current_stage_vote_true_at_hc_stage(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """HC voter sees current_stage_vote=True in the HC_APPROVAL column after casting an approval."""
    (sp, sp_pass), (fc, fc_pass), (sc, sc_pass) = _setup_sp_users(db_session, create_user)

    hc_calling = db_session.exec(select(Calling).where(Calling.name == "High Councilor")).first()
    hc_user, hc_pass = create_user()
    db_session.add(hc_user)
    db_session.commit()
    db_session.refresh(hc_user)
    db_session.add(UserCalling(user_id=hc_user.id, calling_id=hc_calling.id, slot_number=1))
    db_session.commit()
    db_session.refresh(hc_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    # Three SP votes → auto-advances to HC_APPROVAL
    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    fc_headers = {"Authorization": f"Bearer {login_client(client, fc.email, fc_pass)}"}
    sc_headers = {"Authorization": f"Bearer {login_client(client, sc.email, sc_pass)}"}
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=fc_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sc_headers)

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.HC_APPROVAL
    )

    # One HC vote — threshold is 3 so proposal stays at HC_APPROVAL
    hc_headers = {"Authorization": f"Bearer {login_client(client, hc_user.email, hc_pass)}"}
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=hc_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.HC_APPROVAL
    )

    # Fetch board AS the HC voter → should see True in HC column
    r = client.get("/calling-kanban/board", headers=hc_headers)
    assert r.status_code == 200
    board = r.json()

    hc_column = board.get("1", [])
    matching = [p for p in hc_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['1'] for HC voter"
    assert matching[0]["current_stage_vote"] is True, (
        f"HC voter should see current_stage_vote=True in HC column; got {matching[0]['current_stage_vote']}"
    )


def test_board_current_stage_vote_persists_after_revert(
    client: TestClient, auth_headers, db_session: Session, create_user
):
    """After a revert, votes cast during a prior pass at the stage still count.

    Under interval-based vote scoping a vote is valid if its created_at falls within
    ANY interval during which the proposal resided at the stage — including intervals
    that were closed by an admin revert. Reverting back to SP_APPROVAL opens a new
    interval but does not void the votes recorded in the earlier interval.
    """
    (sp, sp_pass), (fc, fc_pass), (sc, sc_pass) = _setup_sp_users(db_session, create_user)

    r = client.post("/calling-kanban/proposals", json=create_proposal_payload(), headers=auth_headers)
    assert r.status_code == 200
    proposal_id = r.json()["id"]

    sp_headers = {"Authorization": f"Bearer {login_client(client, sp.email, sp_pass)}"}
    fc_headers = {"Authorization": f"Bearer {login_client(client, fc.email, fc_pass)}"}

    # All three SP members vote → auto-advances to HC_APPROVAL (closes the first SP interval)
    sc_headers = {"Authorization": f"Bearer {login_client(client, sc.email, sc_pass)}"}
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sp_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=fc_headers)
    client.post(f"/calling-kanban/proposals/{proposal_id}/approvals?approved=true", headers=sc_headers)

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.HC_APPROVAL
    )

    # Admin reverts back to SP_APPROVAL — opens a second SP interval; first interval is preserved
    r = client.post(f"/calling-kanban/proposals/{proposal_id}/revert", headers=auth_headers)
    assert r.status_code == 200

    db_session.expire_all()
    assert (
        get_current_proposal_status(db_session.get(CallingProposal, proposal_id), db_session)
        == KanbanStages.SP_APPROVAL
    )

    # SP voter's original approval falls in the first SP interval and must still be visible
    r = client.get("/calling-kanban/board", headers=sp_headers)
    assert r.status_code == 200
    board = r.json()

    sp_column = board.get("0", [])
    matching = [p for p in sp_column if p["id"] == proposal_id]
    assert matching, f"Proposal {proposal_id} not found in board['0'] after revert"
    assert matching[0]["current_stage_vote"] is True, (
        "Prior-interval vote must persist through a revert; "
        f"current_stage_vote must be True, got {matching[0]['current_stage_vote']}"
    )

    # FC voter's original approval also falls in the first SP interval — must also be visible
    r = client.get("/calling-kanban/board", headers=fc_headers)
    assert r.status_code == 200
    board_fc = r.json()

    sp_column_fc = board_fc.get("0", [])
    matching_fc = [p for p in sp_column_fc if p["id"] == proposal_id]
    assert matching_fc, f"Proposal {proposal_id} not found in board['0'] for FC voter after revert"
    assert matching_fc[0]["current_stage_vote"] is True, (
        "FC prior-interval vote must persist through a revert; "
        f"current_stage_vote must be True, got {matching_fc[0]['current_stage_vote']}"
    )


# ---------------------------------------------------------------------------
# B6 — Unit tests for is_stake_presidency() and can_approve_proposal()
# These tests do NOT need a DB session — all objects are constructed in memory.
# ---------------------------------------------------------------------------

def _make_user_with_calling(calling_name: str) -> User:
    calling = Calling(name=calling_name, max_slots=1, is_public=True)
    uc = UserCalling(calling_id=1, slot_number=1)
    uc.calling = calling
    user = User(email="x@x.com", fname="A", lname="B", password_hash="x", active=True)
    user.callings = [uc]
    return user


def test_is_stake_presidency_true_for_all_presidency_callings():
    for name in ("Stake President", "Stake First Counselor", "Stake Second Counselor"):
        user = _make_user_with_calling(name)
        assert is_stake_presidency(user) is True, f"Expected True for calling '{name}'"


def test_is_stake_presidency_false_for_old_names():
    for name in ("First Counselor", "Second Counselor", "High Councilor"):
        user = _make_user_with_calling(name)
        assert is_stake_presidency(user) is False, f"Expected False for calling '{name}'"


def test_can_approve_proposal_true_for_stake_presidency_and_hc():
    for name in (
        "Stake President",
        "Stake First Counselor",
        "Stake Second Counselor",
        "High Councilor",
    ):
        user = _make_user_with_calling(name)
        assert can_approve_proposal(user) is True, f"Expected True for calling '{name}'"


def test_can_approve_proposal_false_for_old_names():
    for name in ("First Counselor", "Second Counselor", "Executive Secretary", "Ward Clerk"):
        user = _make_user_with_calling(name)
        assert can_approve_proposal(user) is False, f"Expected False for calling '{name}'"


def test_can_approve_proposal_false_for_empty_callings():
    user = User(email="x@x.com", fname="A", lname="B", password_hash="x", active=True)
    user.callings = []
    assert can_approve_proposal(user) is False
