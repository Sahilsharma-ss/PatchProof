ACCOUNTS = {}


def delete_account(user_id):
    ACCOUNTS.pop(user_id, None)
