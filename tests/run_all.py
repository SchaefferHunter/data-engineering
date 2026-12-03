"""Reguläre Testausführung: alle Unit- und Integrationstests nacheinander.

Aufruf im Projektverzeichnis: python -m tests.run_all
Bricht beim ersten fehlgeschlagenen Test mit Fehlermeldung ab.
Kein Test benötigt eine funktionierende externe API.
"""

from tests import (
    smoke_test,
    test_day_ahead,
    test_operational,
    test_units,
    test_weather_forecast,
    test_weather_history,
)


def main() -> None:
    unit_tests = [
        obj for name, obj in vars(test_units).items() if name.startswith("test_")
    ]
    for test in unit_tests:
        test()
        print("OK:", test.__name__)

    counts = {
        "Wetterhistorie": test_weather_history.run(),
        "Ersatzprognose": test_weather_forecast.run(),
        "Verbrauchsfeatures/Persistenz/Abruf": test_day_ahead.run(),
        "Fallback-Steuerung": test_operational.run(),
    }
    smoke_test.main()
    details = ", ".join(f"{n} {name}-Tests" for name, n in counts.items())
    print(f"Alle Tests erfolgreich: {len(unit_tests)} Unit-Tests, {details}, Smoke-Test")


if __name__ == "__main__":
    main()
