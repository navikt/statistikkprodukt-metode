from __future__ import annotations

import logging
import os
import re
from pathlib import Path

import oracledb
import pandas as pd
from pandas import DataFrame
from pydantic import SecretStr
from statistikkprodukt import oracle, csv
from statistikkprodukt.app.models import Kjorelogg, LasteResultat, TableMetadata, Transfer, oslo_now
from statistikkprodukt.config import Configuration, IncrementalMode, Aggregate, Tellepunkt, is_test_id, resolve_config, StorageOption
from statistikkprodukt.oracle.aggregate_table import read_aggregate_last_updated
from statistikkprodukt.prikking import prikking
from statistikkprodukt.version import require_compatible_r_package_interactive

LOGGER = logging.getLogger(__name__)


def last(
        configuration: Configuration,
        config_directory: Path,
        source: StorageOption,
        target: StorageOption,
        input_directory: Path,
        output_directory: Path,
        *,
        selected_tables: list[str] | None = None,
        selected_periods: list[str] | None = None,
        full_relast: bool = False,
        dry_run: bool = False,
) -> None:
    """Kjører valgte aggregater fra valgt kilde til valgt mål."""
    require_compatible_r_package_interactive(offer_installation=True)
    LOGGER.debug(
        "Starter kjøring: kilde=%s, mål=%s, dry_run=%s, full_relast=%s, valgte tabeller=%s.",
        source, target, dry_run, full_relast, selected_tables or "alle",
    )
    aggregates = _select_aggregates(configuration, selected_tables)
    LOGGER.debug("Behandler %d aggregater: %s.", len(aggregates), [a.tabell for a in aggregates])

    transfer = Transfer.from_options(
        configuration,
        source,
        target,
        input_directory,
        output_directory,
        dry_run=dry_run,
    )

    logg = _initialize_kjorelogg(aggregates, configuration, source, target)

    try:
        for aggregate in aggregates:
            resultat = _process_aggregate(
                configuration,
                aggregate,
                config_directory,
                transfer,
                selected_periods=selected_periods,
                full_relast=full_relast,
                dry_run=dry_run,
            )
            logg.resultater.append(resultat)
    except BaseException as exc:
        LOGGER.debug("Kjøringen feilet: %r.", exc)
        logg.fullfor_feil(exc)
        _write_log(configuration, transfer, logg, dry_run=dry_run)
        raise
    else:
        LOGGER.debug("Kjøringen fullført uten feil.")
        logg.fullfor_suksess()
        _write_log(configuration, transfer, logg, dry_run=dry_run)
    finally:
        if transfer.connection is not None:
            LOGGER.debug("Lukker databasetilkoblingen.")
            transfer.connection.close()


def _initialize_kjorelogg(aggregates: list[Aggregate], configuration: Configuration, source: StorageOption,
                          target: StorageOption) -> Kjorelogg:
    logg = Kjorelogg.from_configuration(
        configuration,
        aggregates,
        str(source),
        str(target)
    )
    return logg


def _write_log(
        configuration: Configuration,
        transfer: Transfer,
        logg: Kjorelogg,
        *,
        dry_run: bool,
) -> None:
    """Skriver kjøreloggen til Oracle når kjøringen skriver til databasen."""
    if transfer.target != StorageOption.DB or dry_run or transfer.connection is None:
        LOGGER.debug("Hopper over skriving av kjørelogg (mål=%s, dry_run=%s).", transfer.target, dry_run)
        return
    LOGGER.debug("Skriver kjørelogg med status %s.", logg.status)
    try:
        oracle.write_log(transfer.connection, configuration.connection.schema_name, logg)
    except Exception:
        # En feil i loggingen skal ikke skjule feilen fra selve kjøringen.
        if logg.status == "FEILET":
            LOGGER.exception("Kunne ikke skrive kjøreloggen.")
        else:
            raise


def _select_aggregates(
        configuration: Configuration,
        selected_tables: list[str] | None
) -> list[Aggregate]:
    """Velger alle aggregater eller kontrollerer eksplisitte tabellvalg."""
    if not selected_tables:
        LOGGER.debug("Ingen tabeller valgt; bruker alle aggregater i konfigurasjonen.")
        return configuration.aggregater

    wanted = {name.lower() for name in selected_tables}
    aggregates = [
        aggregate
        for aggregate in configuration.aggregater
        if aggregate.tabell.lower() in wanted
    ]
    unknown = wanted - {aggregate.tabell.lower() for aggregate in aggregates}
    if unknown:
        raise ValueError(f"Fant ikke småaggregatene: {', '.join(sorted(unknown))}.")
    return aggregates


def _knast_warn_if_ident_mismatch(user: str):
    # om vi kjører i KNAST, ta en sjekk om vi bruker personlig bruker for å koble til
    workstation_name = os.getenv("WORKSTATION_NAME")
    if not workstation_name:
        return

    ident_regexp = r"[A-Za-z][0-9]{6}"
    if not re.fullmatch(ident_regexp, workstation_name):
        return

    if workstation_name.upper() not in user.upper():
        LOGGER.warning(
            "KNAST ident %s er ikke brukt i database tilkobling (%s)",
            workstation_name.upper(), user.upper()
        )


def _connect(configuration: Configuration) -> oracledb.Connection:
    """Oppretter Oracle-tilkobling bare når kilden eller målet trenger den."""
    LOGGER.debug("Kobler til Oracle (skjema=%s).", configuration.connection.schema_name)
    user = resolve_config("user", configuration.connection.user)
    _knast_warn_if_ident_mismatch(user)
    password = resolve_config(
        "password",
        configuration.connection.password.get_secret_value(),
        password=True,
    )
    resolved_connection = configuration.connection.model_copy(
        update={
            "user": user,
            "password": SecretStr(password),
        }
    )
    return oracle.connect(resolved_connection)


def _process_aggregate(
        configuration: Configuration,
        aggregate: Aggregate,
        config_directory: Path,
        transfer: Transfer,
        *,
        selected_periods: list[str] | None = None,
        full_relast: bool = False,
        dry_run: bool,
) -> LasteResultat:
    """Lagrer ett aggregat i én transaksjon, deretter oppdateres kommentarer.

    Tilkoblingen må ikke ha andre ucommittede endringer.
    """
    connection = transfer.connection if transfer.target == StorageOption.DB and not dry_run else None
    try:
        resultat = _load_aggregate(
            configuration, aggregate, config_directory, transfer,
            selected_periods=selected_periods, full_relast=full_relast, dry_run=dry_run,
        )
        if connection is not None:
            assert resultat.metadata is not None
            connection.commit()
    except BaseException:
        if connection is not None:
            try:
                connection.rollback()
            except BaseException:
                LOGGER.exception("Kunne ikke rulle tilbake aggregatet %s.", aggregate.tabell)
                transfer.connection = None
                try:
                    connection.close()
                except BaseException:
                    LOGGER.exception("Kunne ikke lukke databasetilkoblingen etter feil.")
        raise

    # Oracle-kommentarer er DDL og må kjøres etter datatransaksjonen.
    if connection is not None:
        try:
            _write_database_comments(
                connection, configuration.connection.schema_name, aggregate, resultat.metadata,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Data for aggregatet {aggregate.tabell} er allerede lagret og committet, "
                "men kommentarene kunne ikke oppdateres fullstendig. "
                "Dataene kan ikke rulles tilbake."
            ) from exc

    LOGGER.info(
        ("%(id)s: Lastet "
         "%(antall_perioder)d perioder, "
         "%(antall_rader)d rader, "
         "%(antall_prikket)d prikket, "
         "derav %(antall_primaerprikket)d primærprikket."),
        {
            "id": aggregate.id,
            "antall_perioder": len(resultat.perioder),
            "antall_rader": resultat.antall_rader,
            "antall_primaerprikket": resultat.antall_primaerprikket,
            "antall_prikket": resultat.antall_prikket,
        },
    )
    return resultat


def _load_aggregate(
        configuration: Configuration,
        aggregate: Aggregate,
        config_directory: Path,
        transfer: Transfer,
        *,
        selected_periods: list[str] | None = None,
        full_relast: bool = False,
        dry_run: bool,
) -> LasteResultat:
    """Leser, prikker og lagrer ett småaggregat, og returnerer hva som ble gjort."""
    LOGGER.debug(
        "Aggregat %s: id=%s, inkrementell strategi=%s, prikking=%s, særskilt=%s.",
        aggregate.tabell, aggregate.id, aggregate.inkrementell_strategi.value,
        aggregate.prikking, aggregate.saerskilt,
    )
    periods_to_load = _get_periods_to_load(
        configuration,
        aggregate,
        config_directory,
        transfer,
        selected_periods=selected_periods,
        full_relast=full_relast,
        dry_run=dry_run,
    )

    antall_perioder_str = str(len(periods_to_load)) if periods_to_load is not None else "alle"
    LOGGER.info("Behandler aggregat %s (id %s), leser %s perioder.", aggregate.tabell, aggregate.id, antall_perioder_str)
    data = _read_input(
        aggregate,
        config_directory,
        transfer,
        periods_to_load=periods_to_load,
    )

    perioder_str = ", ".join(sorted(map(str, data[aggregate.periodisering.kolonne].dropna().unique().tolist())))
    LOGGER.info("%s: Prikker %s perioder (%s).", aggregate.id, antall_perioder_str, perioder_str)
    LOGGER.debug("Kolonner for %s: %s.", aggregate.tabell, list(data.columns))
    dimension_columns = [
        aggregate.periodisering.kolonne,
        *(variable.kolonne for variable in aggregate.variabler),
    ]
    prepub = None
    kontroll_resultater = []

    # prikk hvert tellepunkt for seg
    for tellepunkt in aggregate.tellepunkter:
        LOGGER.info("%s: Prikker tellepunkt %s.", aggregate.id, tellepunkt.kolonne)
        if data.empty:
            prepub_tellepunkt = data[[*dimension_columns, tellepunkt.kolonne]].copy()
            kontroll_tellepunkt = prepub_tellepunkt.assign(primary=0, suppressed=0)
        else:
            prepub_tellepunkt, kontroll_tellepunkt = prikking(
                data[[*dimension_columns, tellepunkt.kolonne]],
                aggregate.periodisering.kolonne,
                aggregate.formula,
                tellepunkt.kolonne,
                aggregate.prikking,
                aggregate.saerskilt,
            )
        _validate_prikking_output(
            dimension_columns, tellepunkt, prepub, prepub_tellepunkt, kontroll_tellepunkt
        )

        # store None instead of na
        values = prepub_tellepunkt[tellepunkt.kolonne]
        prepub_tellepunkt[tellepunkt.kolonne] = values.astype(object).where(
            values.notna(), None
        )

        # prepub beholder en kolonne per tellepunkt
        if prepub is None:
            prepub = prepub_tellepunkt.copy()
        else:
            prepub[tellepunkt.kolonne] = prepub_tellepunkt[tellepunkt.kolonne].array

        # kontroll har én rad per tellepunkt, med tellepunktets navn i egen kolonne
        kontroll_resultat = kontroll_tellepunkt.loc[:, dimension_columns].copy()
        kontroll_resultat["tellepunkt"] = tellepunkt.kolonne
        kontroll_resultat["verdi"] = kontroll_tellepunkt[tellepunkt.kolonne].array
        kontroll_resultat["primary"] = kontroll_tellepunkt["primary"].array
        kontroll_resultat["suppressed"] = kontroll_tellepunkt["suppressed"].array
        kontroll_resultater.append(kontroll_resultat)

    # ensure column order
    prepub = prepub[list(data.columns)]
    kontroll = pd.concat(kontroll_resultater, ignore_index=True)

    perioder = sorted(map(str, prepub[aggregate.periodisering.kolonne].dropna().unique().tolist()))
    LOGGER.debug("Perioder i resultatet for %s: %s.", aggregate.tabell, perioder)
    resultat = LasteResultat(
        id=aggregate.id,
        tabell=aggregate.tabell,
        perioder=perioder,
        antall_rader=len(prepub),
        antall_primaerprikket=int(kontroll["primary"].sum()),
        antall_prikket=int(kontroll["suppressed"].sum()),
        metadata=None,
    )
    metadata = _write_output(
        configuration,
        aggregate,
        prepub,
        kontroll,
        transfer,
        config_directory=config_directory,
        full_relast=full_relast,
        dry_run=dry_run,
    )
    resultat.metadata = metadata

    return resultat


def _validate_prikking_output(
        dimension_columns: list[str],
        tellepunkt: Tellepunkt,
        prepub: pd.DataFrame | None,
        prepub_tellepunkt: pd.DataFrame,
        kontroll_tellepunkt: pd.DataFrame,
) -> None:
    """Kontrollerer at prikkeresultatet for ett tellepunkt kan slås sammen med de andre."""
    required = [*dimension_columns, tellepunkt.kolonne]
    if len(prepub_tellepunkt) != len(kontroll_tellepunkt):
        raise ValueError(
            f"Prikkeresultatene til publikasjon og kontroll for {tellepunkt.kolonne} har ulikt antall rader."
        )
    if any(column not in prepub_tellepunkt.columns for column in required):
        raise ValueError(
            f"Prikkeresultatet til publikasjon for {tellepunkt.kolonne} mangler nødvendige kolonner."
        )
    if any(column not in kontroll_tellepunkt.columns for column in required):
        raise ValueError(
            f"Kontrollresultatet for {tellepunkt.kolonne} mangler nødvendige kolonner."
        )
    if any(column not in kontroll_tellepunkt.columns for column in ("primary", "suppressed")):
        raise ValueError(
            f"Kontrollresultatet for {tellepunkt.kolonne} mangler prikkemarkører."
        )

    if prepub is not None:
        if len(prepub_tellepunkt) != len(prepub):
            raise ValueError(
                "Prikkeresultatene for ulike tellepunkter har ulikt antall rader."
            )
        if not prepub_tellepunkt[dimension_columns].reset_index(drop=True).equals(
                prepub[dimension_columns].reset_index(drop=True)
        ):
            raise ValueError(
                "Prikkeresultatene for ulike tellepunkter har ulike dimensjonsrader."
            )


def _get_periods_to_load(
        configuration: Configuration,
        aggregate: Aggregate,
        config_directory: Path,
        transfer: Transfer,
        *,
        selected_periods: list[str] | None = None,
        full_relast: bool = False,
        dry_run: bool,
) -> list[str] | None:
    """Velger perioder før innlesing; None betyr alle, en tom liste betyr ingen."""
    if full_relast:
        if selected_periods is not None:
            raise ValueError("Full relast kan ikke kombineres med valgte perioder.")
        LOGGER.debug("Full relast av %s: leser alle perioder.", aggregate.tabell)
        return None
    if selected_periods is not None:
        LOGGER.debug("Bruker eksplisitt valgte perioder for %s: %s.", aggregate.tabell, selected_periods)
        return selected_periods
    if transfer.target == StorageOption.CSV or dry_run:
        LOGGER.debug("Leser alle perioder for %s (mål=%s, dry_run=%s).", aggregate.tabell, transfer.target, dry_run)
        return None
    if transfer.connection is None:
        raise RuntimeError("Databasetilkobling mangler.")

    available, existing = _fetch_periods(
        configuration,
        aggregate,
        config_directory,
        transfer,
    )
    LOGGER.debug(
        "Perioder for %s: tilgjengelige=%s, eksisterende=%s, strategi=%s.",
        aggregate.tabell, sorted(available), sorted(existing),
        aggregate.inkrementell_strategi.value,
    )
    missing = available - existing
    if aggregate.inkrementell_strategi == IncrementalMode.OVERSKRIV_EKSISTERENDE_PERIODER:
        periods = sorted(available)
    elif aggregate.inkrementell_strategi == IncrementalMode.LEGG_TIL_NYE_PERIODER:
        periods = sorted(missing)
    else:
        raise NotImplementedError(
            f"Ukjent inkrementell modus: {aggregate.inkrementell_strategi}"
        )
    LOGGER.debug("Perioder som skal lastes for %s: %s.", aggregate.tabell, periods)
    return periods


def _fetch_periods(
        configuration: Configuration,
        aggregate: Aggregate,
        config_directory: Path,
        transfer: Transfer,
) -> tuple[set[str], set[str]]:
    """Henter tilgjengelige perioder fra datakilden og måltabellen."""
    assert transfer.connection is not None, "Databasetilkobling mangler."

    if transfer.source == StorageOption.CSV:
        directory = transfer.input_directory
        data = csv.read_csv(directory, aggregate)
        available = set(data[aggregate.periodisering.kolonne].dropna())
    else:
        sql_text = _read_sql(aggregate, config_directory)
        try:
            available = oracle.read_periods(
                transfer.connection,
                sql_text,
                aggregate.periodisering.kolonne,
            )
        except (ValueError, oracledb.DatabaseError) as exc:
            sql_file_path = (config_directory / aggregate.sporring_sql).resolve()
            exc.add_note(f"SQL filen {sql_file_path} inneholder:\n{sql_text}")
            raise

    existing = oracle.read_target_periods(
        transfer.connection, configuration.connection.schema_name, aggregate
    )
    return available, existing


def _read_sql(aggregate: Aggregate, config_directory: Path) -> str:
    """Leser SQL-filen relativt til konfigurasjonen."""
    sql_path = (config_directory / aggregate.sporring_sql).resolve()
    LOGGER.debug("Leser SQL-fil %s.", sql_path)
    try:
        return sql_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"SQL-filen kan ikke leses: {sql_path}") from exc


def _read_input(
        aggregate: Aggregate,
        config_directory: Path,
        transfer: Transfer,
        *,
        periods_to_load: list[str] | None = None,
) -> pd.DataFrame:
    """Leser aggregatdata fra CSV eller Oracle."""
    LOGGER.debug(
        "Leser inndata for %s fra %s; perioder=%s.",
        aggregate.tabell, transfer.source, "alle" if periods_to_load is None else periods_to_load,
    )
    if transfer.source == StorageOption.CSV:
        directory = transfer.input_directory
        data = csv.read_csv(directory, aggregate)
        if periods_to_load is not None:
            data = data[data[aggregate.periodisering.kolonne].isin(periods_to_load)]
        LOGGER.debug("Leste %d rader fra CSV for %s.", len(data), aggregate.tabell)
        return data
    else:
        if transfer.connection is None:
            raise RuntimeError("Databasetilkobling mangler.")

        sql_text = _read_sql(aggregate, config_directory)
        try:
            return oracle.read_query(
                transfer.connection, sql_text, aggregate, periods_to_load=periods_to_load
            )
        except (ValueError, oracledb.DatabaseError) as exc:
            sql_file_path = (config_directory / aggregate.sporring_sql).resolve()
            exc.add_note(f"SQL filen {sql_file_path} inneholder:\n{sql_text}")
            raise


def _write_output(
        configuration: Configuration,
        aggregate: Aggregate,
        prepub: pd.DataFrame,
        kontroll: pd.DataFrame,
        transfer: Transfer,
        *,
        config_directory: Path,
        full_relast: bool = False,
        dry_run: bool,
) -> TableMetadata | None:
    """Sender prikkede data, kontrolldata og metadata til CSV eller Oracle."""
    LOGGER.debug(
        "Skriver resultat for %s til %s (prepub=%d rader, kontroll=%d rader).",
        aggregate.tabell, transfer.target, len(prepub), len(kontroll),
    )
    if transfer.target == StorageOption.CSV:
        directory = transfer.output_directory
        meta, metadata = _get_meta_table_data(aggregate, configuration, transfer)
        loaded_at = oslo_now().replace(microsecond=0)
        for frame, name in (
            (prepub, aggregate.prepub_tabell),
            (kontroll, aggregate.kontroll_tabell),
            (meta, aggregate.meta_tabell),
        ):
            csv.write_csv(
                frame.assign(dvh_lastet_tid=loaded_at),
                directory, aggregate, name, dry_run=dry_run,
                full_relast=full_relast,
            )
        return metadata
    else:
        return _write_database(
            configuration,
            aggregate,
            prepub,
            kontroll,
            transfer,
            full_relast=full_relast,
            dry_run=dry_run,
        )

def _get_meta_table_data(aggregate: Aggregate, configuration: Configuration, transfer: Transfer) -> tuple[
    DataFrame, TableMetadata]:
    aggregate_last_updated = None
    if transfer.source == StorageOption.DB:
        if transfer.connection is None:
            raise RuntimeError("Databasetilkobling mangler.")

        aggregate_last_updated = read_aggregate_last_updated(
            transfer.connection,
            configuration.connection.schema_name,
            aggregate
        )

        metadata = oracle.read_metadata(
            transfer.connection,
            configuration.connection.schema_name,
            aggregate
        )
    else:
        metadata = TableMetadata.from_aggregate(aggregate)
    meta = pd.DataFrame(
        oracle.metadata_rows(aggregate, metadata, aggregate_last_updated), columns=oracle.META_COLUMNS
    )
    return meta, metadata


def _write_database(
        configuration: Configuration,
        aggregate: Aggregate,
        prepub: pd.DataFrame,
        kontroll: pd.DataFrame,
        transfer: Transfer,
        *,
        full_relast: bool = False,
        dry_run: bool,
) -> TableMetadata | None:
    """Skriver data og metadata til Oracle i kallers transaksjon."""
    schema = configuration.connection.schema_name
    connection = transfer.connection
    results = [
        (aggregate.prepub_tabell, prepub),
        (aggregate.kontroll_tabell, kontroll),
    ]
    if connection is None:
        if not dry_run:
            raise RuntimeError("Databasetilkobling mangler.")

        for table_name, frame in results:
            if full_relast:
                LOGGER.info(
                    "Ville slettet alle rader fra %s.%s før innsetting av %d rader.",
                    schema,
                    table_name,
                    len(frame),
                )
                continue
            LOGGER.info(
                "Ville skrevet %d rader til %s.%s.",
                len(frame),
                schema,
                table_name,
            )
        return None

    metadata = None
    if not dry_run:
        LOGGER.debug("Leser metadata for %s.", aggregate.tabell)
        if is_test_id(aggregate.id):
            LOGGER.warning(
                "Data for %s legges inn uten gyldig NAV-ID (id='%s'). "
                "Disse dataene må fjernes før publisering.",
                aggregate.tabell,
                aggregate.id,
            )
        metadata = oracle.read_metadata(connection, schema, aggregate)

    for table_name, frame in results:
        oracle.write_result(
            connection,
            schema,
            aggregate,
            table_name,
            frame,
            full_relast=full_relast,
            dry_run=dry_run,
        )

    if not dry_run:
        assert metadata is not None
        LOGGER.info("Oppdaterer metadatatabellen %s.", aggregate.meta_tabell)
        oracle.write_metadata_table(connection, schema, aggregate, metadata)
    return metadata


def _write_database_comments(
        connection: oracledb.Connection,
        schema: str,
        aggregate: Aggregate,
        metadata: TableMetadata,
) -> None:
    """Oppdaterer Oracle-kommentarer etter at aggregatdata er committet."""
    LOGGER.info("Oppdaterer kommentarer for %s.", aggregate.prepub_tabell)
    oracle.write_comments(connection, schema, aggregate.prepub_tabell, metadata)
    LOGGER.info("Oppdaterer kommentarer for %s.", aggregate.kontroll_tabell)
    oracle.write_kontroll_comments(connection, schema, aggregate.kontroll_tabell, aggregate, metadata)
