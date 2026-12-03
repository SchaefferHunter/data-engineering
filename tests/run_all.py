"""Reguläre Testausführung: alle Unit- und Integrationstests nacheinander.

Aufruf im Projektverzeichnis: python -m tests.run_all
Bricht beim ersten fehlgeschlagenen Test mit Fehlermeldung ab.
"""

from tests import smoke_test, test_units, test_weather_forecast, test_weather_history


def main() -> None:
    unit_tests = [
        obj for name, obj in vars(test_units).items() if name.startswith("test_")
    ]
    for test in unit_tests:
        test()
        print("OK:", test.__name__)

    history_count = test_weather_history.run()
    forecast_count = test_weather_forecast.run()
    smoke_test.main()
    print(
        f"Alle Tests erfolgreich: {len(unit_tests)} Unit-Tests, "
        f"{history_count} Wetterhistorie-Tests, {forecast_count} Ersatzprognose-Tests, Smoke-Test"
    )


if __name__ == "__main__":
    main()
