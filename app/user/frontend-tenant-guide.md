# Frontend guide: Tenants (multi-tenant SaaS)

Updated Dec 17, 2026. Replaces `docs/frontend-tenant-prompt.md`. Every behaviour below was checked against the backend code (`tenants_router`, `invite_router`, `members_router`, `member_service`, `invite_service`, `user_router`, `token.py`, `module_access.py`) and the tests in `test_tenancy.py`.

## 1. Context

A **tenant** is one customer organisation. Every user belongs to exactly one tenant (`user.client_id` = tenant id).

| Role | Can do |
|---|---|
| `super_admin` | Platform owner. Manages ALL tenants. Never locked out by a suspension. Passes every module check |
| `admin` | Tenant admin. Invites staff, grants roles, deactivates members, renames the tenant |
| `manager`, `moderator`, `user` | Staff. No management rights |

Each tenant has a list of enabled business modules: `billiard`, `payments`, `product`, `hydro`, `cms`, `ai_vision`, `jackpot`, `android`, `camera`. The platform admin switches them per tenant.

## 2. Rules (unchanged)

1. Mirror the existing User List feature: folders, `apiClient`, route registration, nav item, role guards, `useAlert`, `parseApiErrors`, yup file, common components, Tailwind, i18n in BOTH locale files.
2. Types come from the generated schema (`npm run gen:api`, backend restarted first). No hand-written API types, no `any`.
3. No hard-coded English strings. Never log tokens or passwords.
4. **Do not send the `Authorization` header on `POST /users/` (sign-up) or on `/invites/lookup` and `/invites/accept`.** A valid token on sign-up makes the server treat the call as "an admin creates a user", so a staff token gets `403` and an admin token creates a user in the admin's tenant instead of a new tenant.

## 3. API contract

| Purpose | Call | Who | Notes |
|---|---|---|---|
| Sign up a new tenant | `POST /users/` with `tenant_name` (required) | public | Signer becomes admin of the new tenant. Missing name: `400 tenant_name is required to register a tenant`. Duplicate: `400 Email already exists` / `Username already exists` |
| My tenant | `GET /tenants/me` | any member | `TenantOut` {id, name, is_active, owner_user_id, created_at, modules[], user_count} |
| Rename my tenant | `PUT /tenants/me` {name} | admin | name 2 to 100 chars |
| List tenants | `GET /tenants?skip&limit&search` | super_admin | `limit` 1 to 500, default 100. **No total count**: load more until a page comes back shorter than `limit` |
| Create tenant | `POST /tenants` {name, admin_email, modules?} | super_admin | Emails an invitation to `admin_email`. `409 This e-mail already belongs to a user` |
| Known modules | `GET /tenants/modules` | super_admin | `string[]` |
| One tenant | `GET /tenants/{id}` | super_admin | |
| Edit / suspend | `PATCH /tenants/{id}` {name?, is_active?, modules?} | super_admin | Unknown module: `422` |
| Invite staff | `POST /invites` {email, role="user", client_id?} | admin, super_admin | `client_id` only honoured for super_admin (others get `404`). Answer is always `{"msg": "Invitation sent"}` |
| List invitations | `GET /invites?pending_only&client_id` | admin | Newest first, max 200. **A super_admin without `client_id` gets the platform tenant's invitations, not the one being viewed: always pass `client_id`** |
| Revoke invitation | `DELETE /invites/{id}?client_id=` | admin | See section 6 |
| Invite lookup | `POST /invites/lookup` {token} | public | {email, tenant_name, role} |
| Accept invite | `POST /invites/accept` {token, username, password, first_name?, last_name?, phone_number?} | public | {msg} |
| Grant role | `POST /members/{user_id}/roles` {role} | admin | `role` is the role NAME |
| Remove role | `DELETE /members/{user_id}/roles/{role_name}` | admin | |
| (De)activate | `PATCH /members/{user_id}/status` {is_active} | admin | See section 7 |
| Roles for dropdowns | `GET /roles` | any | Tenant members only see `admin`, `manager`, `moderator`, `user`, and only those that exist in the database |
| Users | `GET /users` | admin | Scoped to the caller's tenant; super_admin sees all |

Notes that differ from the first version of this guide:

- `GET /roles` lists only roles that exist. A fresh database has `super_admin`, `admin`, `user`, `moderator`. **`manager` exists only after the platform admin creates it**, so build the role select from the response, never from a fixed list.
- `POST /invites` says "sent" even when nothing was sent (the address already has an account in another tenant). Success text must not promise delivery: "If this address can receive it, an invitation was sent."
- The invitation `status` is `pending`, `accepted`, `revoked` or `expired`. A new invitation to the same address revokes the earlier pending one, so you will see `revoked` rows you did not revoke yourself.
- `POST /invites` limits 3 invitations per address per day (`400 Too many invitations were sent to this address today`).

## 4. Screens

1. **Sign up**: add required "Tenant / organisation name", send as `tenant_name`, no token.
2. **My tenant** (all members; admin can rename): name, status, user count, modules as badges.
3. **Tenants list** (super_admin, new nav item): table with search and "Load more", columns name, status chip, modules, user_count, created. Row actions: edit modules (checkboxes from `GET /tenants/modules`), rename, suspend / reactivate (confirm dialog), open tenant users. "Create tenant" form, success text "Invitation sent to ...".
4. **User List additions** (admin): Invite staff modal (email, role select), Invitations tab with status chips and Revoke, per-row grant/remove role and Deactivate/Reactivate (prefer over Delete; keep Delete with a warning). Disable actions on your own row. super_admin: Tenant column (map `client_id` to tenant name from a cached `GET /tenants`) and a tenant filter.
5. **Accept invitation** `/accept-invite?token=...` (public, outside the auth layout): lookup on load, form username / password / optional names / phone, token only in URL or state, never in storage.
6. **Module gating**: load `GET /tenants/me` after login and on refresh. Hide nav items and guard routes for modules the tenant lacks. `super_admin` sees everything.
7. **Suspended tenant**: clear the session and show the "tenant suspended" screen, handled once in the `apiClient` interceptor.

## 5. Exact server messages and what to do

Branch on status and match the `detail` text as below. These strings are not stable codes (a backend change is proposed, section 9), so keep them in one constants file.

| Status | `detail` | UI |
|---|---|---|
| 403 | `This tenant is suspended` | Clear session, suspended screen (not for super_admin) |
| 403 | `The '<module>' module is not enabled for your organization` | "Not enabled for your organisation" page. Note the server spells it with a **z** |
| 403 | `Only the platform super admin can manage this account` | Show as is |
| 400 | `A tenant must keep at least one active admin` | Show as is (`parseApiErrors`) |
| 400 | `You cannot change your own status` | Show as is |
| 400 | `Invalid or expired invitation` | Accept page: "invalid or expired" + link to login |
| 409 | `Username already taken` (or `Username or email is already taken` on a race) | Under the username field |
| 409 | `This person is already a member of the tenant` | Invite modal |
| 422 | pydantic list | Map with `parseApiErrors`. Password messages arrive as `Value error, Password must be at least 8 characters` / `... too long (max 72 bytes)` |
| 404 | `User not found`, `Invitation not found`, `Tenant not found`, `Not found` | "Not found", never hint it exists elsewhere |

**Cross-tenant is not uniformly 404.** `/members/*`, `/invites/*` and `/tenants/*` answer `404`. The older `/users/{id}` routes answer `403 Not authorized...` for another tenant's user. Treat both as "not found" or "not allowed" in the UI. `DELETE /users/{id}` on the last admin answers `400 Failed to delete user` (generic text), not the last-admin message.

## 6. Revoking a pending invitation

Call: `DELETE /invites/{id}` (add `?client_id=<tenant>` when a super_admin is acting on another tenant). Answer: `200 {"msg": "Invitation revoked"}`.

| Case | Result |
|---|---|
| Invitation is `pending` | `200`; the row becomes `revoked` |
| Invitation is `expired` | `200`; allowed (server only checks it was not accepted or revoked) |
| Already `accepted` or `revoked`, or unknown id | `404 Invitation not found` |
| Invitation belongs to another tenant (admin) | `404 Invitation not found` |
| Caller is not admin | `403` |

UI rules:

1. Show Revoke only on rows with status `pending` (optionally `expired`). Confirm first.
2. After success refetch `GET /invites`; do not patch the row locally.
3. On `404` show "Invitation not found" and refetch (someone else may have revoked or the person accepted).
4. A revoked link then fails on the accept page: lookup returns `400 Invalid or expired invitation` (same text as expired, on purpose).

## 7. Deactivating a user and the "last admin" guard

Call: `PATCH /members/{user_id}/status` with `{"is_active": false}` (or `true` to reactivate). Answer: `200 {"msg": "Member deactivated"}` or `"Member activated"`.

The server checks in this order:

| Order | Check | Result |
|---|---|---|
| 1 | Target not in your tenant | `404 User not found` |
| 2 | Target is a super_admin and you are not | `403 Only the platform super admin can manage this account` |
| 3 | Target is yourself | `400 You cannot change your own status` |
| 4 | Deactivating an admin who is the last active admin of the tenant | `400 A tenant must keep at least one active admin` |

Because check 3 runs before check 4, **a sole admin deactivating their own row gets the "own status" message, not the last-admin message**. To see the last-admin message in a test:

| Scenario | How |
|---|---|
| Remove the role | Sole admin A calls `DELETE /members/{A}/roles/admin`: `400 A tenant must keep at least one active admin` |
| Super admin acts | Tenant has one active admin; super_admin calls `PATCH /members/{admin}/status` `{is_active:false}`: same `400` |
| Two admins | A and B are admins. A deactivates B (`200`). Now A is the last admin: super_admin deactivating A gets the `400`; A cannot deactivate self (own-status message) |

UI rules:

1. Disable Deactivate / Delete / role removal on your own row (the server still protects you).
2. Show the server text from `parseApiErrors` in an alert. Do not replace it with your own text, and do not change the row state on `400`.
3. After `200` refetch the user list.
4. A deactivated user cannot use their token: the next request returns `401 Could not validate credentials`. Your existing `401` handling logs them out. Today **login itself still succeeds** for a deactivated user and the `401` comes on the next call (for example `/auth/me`), so on a `401` right after login show "Your account is disabled, contact your administrator" instead of looping to the login page.
5. Reactivate uses the same call with `true`. A tenant's deactivated members do not count as admins for the guard.
6. `is_active` is **not in the `GET /users` response today** (`UserOut` has no such field). If your row state comes from somewhere else, tell me where; otherwise the list cannot show who is deactivated until the backend adds it (section 9, item 1).

## 8. Verification matrix (two tenants A and B)

Mark each row Pass / Fail / Not run and send the failures with the request and response.

| # | Scenario | Expected |
|---|---|---|
| 1 | Sign up with tenant name, no token | New tenant, signer is admin, lands on login |
| 2 | Sign up without tenant name (form bypassed) | `400`, shown on the field |
| 3 | Admin renames tenant | Name updates on My tenant and nav |
| 4 | Staff opens My tenant, tries rename | Read only, `403` handled |
| 5 | super_admin creates tenant with modules | Success text with the email, row in list |
| 6 | Suspend tenant, then that tenant's admin makes any call | Session cleared, suspended screen; super_admin unaffected |
| 7 | Reactivate | Admin can log in and work again |
| 8 | Remove module `hydro` from A | Nav item hidden, direct URL shows the not-enabled page |
| 9 | Invite staff in A, accept link | User appears in A only, role correct |
| 10 | Accept page: bad token, expired token, used token | "Invalid or expired" + login link |
| 11 | Accept with taken username | `409` under the username field, form keeps values |
| 12 | Accept with weak password / bad username | `422` mapped to fields |
| 13 | **Revoke a pending invitation** | Row becomes `revoked`, link now invalid, Revoke hidden |
| 14 | Revoke an already revoked or accepted one | `404` shown, list refetched |
| 15 | **Deactivate a staff member** | `200`, row shows deactivated, that user's next call is `401` |
| 16 | Reactivate that member | `200`, user can use a fresh login |
| 17 | **Sole admin removes own admin role** | `400 A tenant must keep at least one active admin` shown as is |
| 18 | **Sole admin deactivates self** | Button disabled; forced call shows `You cannot change your own status` |
| 19 | **Two admins: deactivate the other, then super_admin deactivates the last** | Last one gives the last-admin message |
| 20 | Admin of A opens users, invitations, roles of B (URLs by id) | Never listed; by id `404` or `403`, shown as not found |
| 21 | Admin tries to grant `super_admin` | `403 You cannot grant this role` shown as is |
| 22 | super_admin Tenant column and filter | Names resolved from the cached tenant list |
| 23 | super_admin views another tenant's invitations | Request carries `client_id` |
| 24 | Delete the last admin | `400 Failed to delete user` with the delete warning shown first |

## 9. Backend changes proposed from this check (frontend impact)

1. Add `is_active` to `UserOut` so the list can show and filter deactivated members. Regenerate `schema.d.ts` after.
2. Reject a deactivated user or a suspended tenant at `POST /auth/login` (`403`), so no token is issued.
3. Return a machine code beside `detail` (for example `{"detail": "...", "code": "TENANT_SUSPENDED"}`), so the interceptor stops matching English text.
4. Apply `require_module(...)` per router in `main.py`. Today only the route test uses it, so hiding nav items is not yet enforced by the server.
5. Create the `manager` role in the default roles.
