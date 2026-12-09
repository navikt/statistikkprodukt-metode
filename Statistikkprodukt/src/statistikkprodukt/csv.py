import logging
from pathlib import Path

import pandas as pd
from statistikkprodukt.config import Aggregate, IncrementalMode, validate_period

LOGGER = logging.getLogger(__name__)


def read_csv(directory: Path, aggregate: Aggregate) -> pd.DataFrame:
    """Leser og validerer aggregatets CSV-inndata."""
    path = (directory / f"{aggregate.tabell}.csv").resolve()
    LOGGER.debug("Leser CSV-fil %s.", path)
    try:
        period_columns = {
            column: "string" for column in pd.read_csv(path, nrows=0).columns
            if column.lower() == aggregate.periodisering.kolonne
        }
        frame = pd.read_csv(path, dtype=period_columns)
    except OSError as exc:
        raise ValueError(f"Kan ikke lese CSV-filen {path}.") from exc
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as exc:
        raise ValueError(f"CSV-filen {path} har et ugyldig format.") from exc

    LOGGER.debug("Leste %d rader og %d kolonner fra %s.", len(frame), len(frame.columns), path)
    validate_columns(frame, aggregate)
    for period in frame[aggregate.periodisering.kolonne].unique():
        validate_period(period)

    return frame


def validate_columns(frame: pd.DataFrame, aggregate: Aggregate) -> None:
    """Kontrollerer at CSV-kolonnene stemmer med aggregatkonfigurasjonen."""
    actual_by_lower = {str(column).lower(): column for column in frame.columns}
    if len(actual_by_lower) != len(frame.columns):
        raise ValueError(f"CSV-filen for {aggregate.tabell} har kolonner med like navn.")

    expected = [
        aggregate.periodisering.kolonne,
        *(variable.kolonne for variable in aggregate.variabler),
        *(tellepunkt.kolonne for tellepunkt in aggregate.tellepunkter),
    ]
    missing = [column for column in expected if column.lower() not in actual_by_lower]
    unexpected = [
        column for column in frame.columns
        if str(column).lower() not in {name.lower() for name in expected}
    ]

    LOGGER.debug("Validerer kolonner for %s: forventet=%s, faktisk=%s.", aggregate.tabell, expected, list(frame.columns))
    if missing or unexpected:
        details = []
        if missing:
            details.append(f"mangler: {', '.join(missing)}")
        if unexpected:
            details.append(f"ukjente: {', '.join(map(str, unexpected))}")
        raise ValueError(f"Kolonnene i {aggregate.tabell}.csv stemmer ikke ({'; '.join(details)}).")

    rename_columns = {
        actual_by_lower[column.lower()]: column for column in expected
    }
    frame.columns = [rename_columns.get(column, column) for column in frame.columns]


def write_csv(
        frame: pd.DataFrame,
        directory: Path,
        aggregate: Aggregate,
        name: str,
        *,
        full_relast: bool = False,
        dry_run: bool,
) -> None:
    """Skriver aggregatresultatet til {name}.csv med konfigurert inkrementell oppførsel."""
    path = (directory / f"{name}.csv").resolve()
    if frame.empty and not full_relast:
        LOGGER.info(f"Ingen rader for {name}; CSV-filen endres ikke.")
        return

    if aggregate.inkrementell_strategi != IncrementalMode.OVERSKRIV_EKSISTERENDE_PERIODER:
        LOGGER.warning("CSV filer overskrives også når inkrementell modus er satt til %s.",
                       aggregate.inkrementell_strategi.value)

    if dry_run:
        LOGGER.info(f"Ville skrevet {len(frame)} rader til {path} (dry_run=True).")
        return
    else:
        LOGGER.info("Skriver %d rader til %s.", len(frame), path)

    directory.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False)
