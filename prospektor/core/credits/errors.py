"""What a credit operation refuses with. `code` is the API's error code."""


class InsufficientCredits(Exception):
    """402: the balance does not cover one lead of this search."""

    code = "insufficient_credits"

    def __init__(self, balance: int, needed: int):
        self.balance = balance
        self.needed = needed
        if balance <= 0:
            message = "No credits left (balance 0). Ask for a top-up before starting a search."
        else:
            message = f"Not enough credits: one lead in this search costs {needed} and the balance is {balance}."
        super().__init__(message)


class BudgetTooSmall(ValueError):
    """422: the request's `budget` is below the cost of one lead."""

    code = "budget_too_small"

    def __init__(self, budget: int, needed: int):
        self.budget = budget
        self.needed = needed
        super().__init__(f"One lead in this search costs {needed} credits; the budget is {budget}.")


class UnknownOrg(LookupError):
    def __init__(self, org_id: str):
        super().__init__(f"No organisation {org_id}.")


class LedgerConflict(RuntimeError):
    """A ledger row that the locks say cannot exist already does. Nothing was applied; the transaction must roll back."""
