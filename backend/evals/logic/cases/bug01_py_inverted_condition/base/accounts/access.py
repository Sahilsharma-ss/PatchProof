def can_withdraw(account, amount):
    if not account.active:
        return False
    if amount <= 0:
        return False
    return account.balance >= amount
