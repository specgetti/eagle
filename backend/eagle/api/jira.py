"""Jira sites: the Atlassian account Eagle reads linked issues with."""

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from eagle.deps import AdminUser, Box, CurrentUser, DbSession, audit
from eagle.jira import JiraClient, JiraError, JiraRefError, SiteRef, normalize_site_url, parse_ref
from eagle.models import JiraSite
from eagle.schemas import JiraSiteIn, JiraSiteOut, JiraSitePublic, JiraSiteTestIn, JiraSiteTestOut

router = APIRouter(tags=["jira"])


def jira_transport(request: Request):
    """Tests replace this with a fake Jira."""
    return getattr(request.app.state, "jira_transport", None)


async def _site_or_404(db, site_id: int) -> JiraSite:
    row = await db.get(JiraSite, site_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Jira site not found")
    return row


async def _unique_url(db, body: JiraSiteIn, site_id: int | None = None) -> str:
    try:
        url = normalize_site_url(body.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    clash = await db.scalar(select(JiraSite.id).where(JiraSite.url == url, JiraSite.id != site_id))
    if clash:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{url} is already configured")
    return url


@router.get("/jira/sites", response_model=list[JiraSitePublic])
async def available_sites(_: CurrentUser, db: DbSession) -> list[JiraSite]:
    """Configured sites (no credentials), so the submit form knows whether to offer Jira."""
    return list(await db.scalars(select(JiraSite).order_by(JiraSite.id)))


@router.get("/jira-sites", response_model=list[JiraSiteOut])
async def list_sites(_: AdminUser, db: DbSession) -> list[JiraSite]:
    return list(await db.scalars(select(JiraSite).order_by(JiraSite.url)))


@router.post("/jira-sites", response_model=JiraSiteOut, status_code=201)
async def create_site(body: JiraSiteIn, admin: AdminUser, db: DbSession, box: Box) -> JiraSite:
    url = await _unique_url(db, body)
    if not body.token:
        raise HTTPException(422, "An API token is required")
    row = JiraSite(
        url=url,
        email=body.email.strip(),
        encrypted_token=box.encrypt(body.token.strip()),
        token_expires_on=body.token_expires_on,
    )
    db.add(row)
    audit(db, admin, "jira_site.created", target=url)
    await db.commit()
    return row


@router.put("/jira-sites/{site_id}", response_model=JiraSiteOut)
async def update_site(
    site_id: int, body: JiraSiteIn, admin: AdminUser, db: DbSession, box: Box
) -> JiraSite:
    row = await _site_or_404(db, site_id)
    row.url = await _unique_url(db, body, site_id)
    row.email = body.email.strip()
    row.token_expires_on = body.token_expires_on
    if body.token:
        row.encrypted_token = box.encrypt(body.token.strip())
    audit(db, admin, "jira_site.updated", target=row.url, details={"new_token": bool(body.token)})
    await db.commit()
    return row


@router.delete("/jira-sites/{site_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_site(site_id: int, admin: AdminUser, db: DbSession) -> None:
    row = await _site_or_404(db, site_id)
    await db.delete(row)
    audit(db, admin, "jira_site.deleted", target=row.url)
    await db.commit()


@router.post("/jira-sites/{site_id}/test", response_model=JiraSiteTestOut)
async def test_site(
    site_id: int, body: JiraSiteTestIn, request: Request, _: AdminUser, db: DbSession, box: Box
) -> JiraSiteTestOut:
    """Sign in, find the custom fields, and optionally read one issue."""
    row = await _site_or_404(db, site_id)
    issue_key = None
    if body.issue_key and body.issue_key.strip():
        try:
            _, issue_key = parse_ref(body.issue_key, [SiteRef(row.id, row.url)])
        except JiraRefError as exc:
            raise HTTPException(422, str(exc)) from exc

    client = JiraClient(
        row.url, row.email, box.decrypt(row.encrypted_token), jira_transport(request)
    )
    async with client:
        try:
            me = await client.connect()
            fields = await client.field_ids()
        except JiraError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
        result = JiraSiteTestOut(
            account=me.get("displayName") or me.get("emailAddress") or me.get("accountId") or "?",
            api="gateway" if client.via_gateway else "site",
            fields=fields,
            issue_key=issue_key,
        )
        if issue_key:
            try:
                issue = await client.issue(issue_key)
                result.issue_title = (issue.get("fields") or {}).get("summary")
            except JiraError as exc:
                result.issue_error = str(exc)
    return result
