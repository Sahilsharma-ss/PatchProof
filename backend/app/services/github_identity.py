"""
Which GitHub App installations belong to a signed-in user.

The match is on the account's immutable numeric id, never on its login: a login can be renamed and the old one claimed by
someone else, which would hand that person's installation (and so their private repositories) to a user whose stored
login happens to equal it (docs/21_M1_Closure.md, concern 2).

GitHub documents an installation's `account` as either a Simple User (`id`, `login`, `type`) or an Enterprise (`id`, no
`type`), so an id alone is not enough: an enterprise id lives in another namespace and could equal a user id. Only an
account of type "User" can be the signed-in person. An installation the owner has suspended (`suspended_at` set) grants
nothing. Organization accounts are not matched here: that is a separate milestone.
"""
from __future__ import annotations

from typing import Any, Iterable


def is_users_installation(installation: dict[str, Any], github_user_id: int) -> bool:
    if isinstance(github_user_id, bool) or not isinstance(github_user_id, int):
        return False
    account = installation.get("account")
    if not isinstance(account, dict) or account.get("type") != "User":
        return False
    account_id = account.get("id")
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id != github_user_id:
        return False
    return not installation.get("suspended_at")


def select_user_installations(installations: Iterable[dict[str, Any]], github_user_id: int) -> list[dict[str, Any]]:
    return [i for i in installations if is_users_installation(i, github_user_id)]
