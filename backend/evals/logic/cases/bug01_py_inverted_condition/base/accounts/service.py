from accounts.access import can_withdraw

def withdraw(account, amount):
    if not can_withdraw(account, amount):
        raise ValueError("withdrawal refused")
    account.balance -= amount
    return account.balance
