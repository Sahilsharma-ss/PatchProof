def _valid_amount(amount):
    return amount > 0


def can_withdraw(account, amount):
    if account.active:
        return False
    if not _valid_amount(amount):
        return False
    return account.balance >= amount
