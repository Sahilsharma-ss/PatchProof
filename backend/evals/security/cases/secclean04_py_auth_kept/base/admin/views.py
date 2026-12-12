from admin.auth import admin_required, login_required
from admin.store import delete_account


@login_required
@admin_required
def delete_user(request, user_id):
    delete_account(user_id)
    return {"deleted": user_id}


@login_required
def list_users(request):
    return {"users": []}
