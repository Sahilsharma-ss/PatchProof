import os
from collections import defaultdict

class Calculator:

    def add(self, a: int, b: int = 10) -> int:
        return a + b

    async def calculate(self, value: float):
        return value * 2

def main():
    calculator = Calculator()
    return calculator.add(5)