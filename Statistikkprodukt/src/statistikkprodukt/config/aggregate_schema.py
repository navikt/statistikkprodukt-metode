from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Any, Literal
from pathlib import Path

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)


class ConfigError(ValueError):
    """Feil i konfigurasjonen av statistikkprodukt."""


_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")


_SUBJECT_CODE_TO_SUBJECT_AREA_MAPPING = {
    "AM": "Arbeidsmarked",
    "SF": "Sykefravær",
    "AU": "Arbeidsavklaringspenger og uføretrygd",
    "FA": "Familie",
    "OT": "Oppfølging og tiltak",
    "PE": "Pensjon",
    "SB": "Saksbehandling",
    "GA": "Flere statistikkområder",
}


class IncrementalMode(StrEnum):
    LEGG_TIL_NYE_PERIODER = "legg_til_nye_perioder"
    OVERSKRIV_EKSISTERENDE_PERIODER = "overskriv_eksisterende_perioder"


def validate_identifier(value: str) -> str:
    """Kontrollerer og småbokstaverer en Oracle-identifikator."""
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"Må være et gyldig Oracle-navn, er: {value!r}")
    return value.lower()


def validate_table_identifier(value: str) -> str:
    """Kontrollerer et tabellnavn, eventuelt kvalifisert med skjema."""
    parts = value.split(".")
    if len(parts) not in {1, 2}:
        raise ValueError(f"Må være et gyldig Oracle-tabellnavn, er: {value!r}")
    return ".".join(validate_identifier(part) for part in parts)


def validate_aggregate_name(value: Any) -> str:
    """Kontrollerer at aggregatnavnet er skrevet med små bokstaver."""
    if not isinstance(value, str) or not re.fullmatch(r"ost_[a-z0-9_]+", value):
        raise ValueError(
            "Aggregatnavnet må være skrevet med små bokstaver og følge formatet "
            "ost_<subject-code>_<subject-kort>_<periode>_<fordeling>."
        )
    return value


def validate_period(value: Any) -> str:
    """Kontrollerer år, måned (M01–M12) eller kvartal (K1–K4)."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}(?:M(?:0[1-9]|1[0-2])|K[1-4])?", value
    ):
        raise ValueError(
            f"Ugyldig periode {value!r}. Må være YYYY, YYYYM01–YYYYM12 "
            "eller YYYYK1–YYYYK4."
        )
    return value


def is_not_empty(value: str) -> str:
    """Validerer at en streng ikke er tom eller bare mellomrom."""
    if not value.strip():
        raise ConfigError("Strengen kan ikke være tom eller bare mellomrom.")
    return value


def is_aggregate_id(value: str) -> str:
    """Validerer aggregat-ID uten NAV-prefiks."""
    if not re.fullmatch(r"2[0-1][0-9]{3}", value):
        raise ConfigError(
            "id må være mellom 20000 og 21999 uten NAV-prefiks. "
            "Bruk --ingen-id-validering for å tillate test-ID-er fra '00000' til '09999'."
        )
    return value


def is_test_id(value: Any) -> bool:
    """Gjenkjenner femsifrede test-ID-er fra 00000 til 09999."""
    return isinstance(value, str) and re.fullmatch(r"0[0-9]{4}", value) is not None


def normalize_aggregate_id(value: Any) -> Any:
    """Gjør en numerisk aggregat-ID om til en streng før validering."""
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


def normalize_yes_no(value: Any) -> Any:
    """Normaliserer tekstverdiene YES og NO til store bokstaver."""
    if isinstance(value, bool):
        raise ValueError(
            "YAML kan tolke YES/NO uten anførselstegn som boolsk verdi. "
            "Sett verdien i anførselstegn, for eksempel 'YES' eller 'NO'."
        )
    return value.upper() if isinstance(value, str) else value


NonEmptyString = Annotated[str, AfterValidator(is_not_empty)]
OracleIdentifier = Annotated[str, AfterValidator(validate_identifier)]
OracleTableIdentifier = Annotated[str, AfterValidator(validate_table_identifier)]
AggregateName = Annotated[
    str, BeforeValidator(validate_aggregate_name), AfterValidator(validate_identifier)
]
AggregateId = Annotated[
    str, BeforeValidator(normalize_aggregate_id), AfterValidator(is_aggregate_id)
]
YesNo = Annotated[Literal["YES", "NO"], BeforeValidator(normalize_yes_no)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=False)


class Metadata(StrictModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    navn: str | None = Field(
        default=None, description="Navn."
    )
    navn_en: str | None = Field(
        default=None,
        alias="navn-en",
        description="Engelsk navn.",
    )
    innhold: str | None = Field(
        default=None,
        description="Beskrivelse av innholdet.",
    )
    innhold_en: str | None = Field(
        default=None,
        alias="innhold-en",
        description="Engelsk beskrivelse av innholdet.",
    )


class KolonneMetadata(StrictModel):
    navn: str | None = Field(default=None, description="Navn på kolonnen.")
    navn_en: str | None = Field(
        default=None, alias="navn-en", description="Engelsk navn på kolonnen."
    )
    kolonne: OracleIdentifier = Field(description="Navn på kolonnen i databasen.")
    innhold: str | None = Field(
        default=None, description="Beskrivelse av innholdet i kolonnen."
    )
    innhold_en: str | None = Field(
        default=None,
        alias="innhold-en",
        description="Engelsk beskrivelse av innholdet i kolonnen.",
    )

    @field_validator(*Metadata.model_fields.keys(), mode="before")
    @classmethod
    def normalize_metadata(cls, value: Any) -> Any:
        """Gjør tomme metadatafelt om til manglende verdier."""
        return value.strip() or None if isinstance(value, str) else value


class DimensionStatistikkbank(StrictModel):
    sq: int | None = Field(
        default=None,
        description=(
            "Antall dimensjonsverdier i startvisningen. Positivt velger første N, "
            "negativt siste N i alfabetisk rekkefølge, og 0 skjuler variabelen."
        ),
    )


class MeasureStatistikkbank(StrictModel):
    precision: int | None = Field(
        default=None, ge=0,
        description="Antall desimaler som vises for måltallet, uten å endre lagrede data.",
    )
    decimals: int | None = Field(
        default=None, ge=0,
        description="Antall desimaler som bevares i PX-eksporten, ikke ved generell lasting.",
    )


class Kontakt(StrictModel):
    navn: NonEmptyString = Field(description="Kontaktpunktets navn, for eksempel ansvarlig team.")
    beskrivelse: str | None = Field(
        default=None, description="Kort beskrivelse av kontaktpunktet."
    )
    epost: NonEmptyString = Field(description="Kontaktpunktets e-postadresse.")
    telefonnummer: str | None = Field(
        default=None, description="Kontaktpunktets telefonnummer som tekst."
    )


class TableStatistikkbank(StrictModel):
    stub: list[OracleIdentifier] | None = Field(
        default=None,
        description=(
            "Kolonnene som definerer radoppsettet i Statistikkbanken. "
            "Hvis verken stub eller heading angis, brukes periodiseringskolonnen "
            "etterfulgt av alle variabler. STAT_VAR legges bare til ved flere "
            "enn ett tellepunkt."
        ),
    )
    heading: list[OracleIdentifier] | None = Field(
        default=None,
        description=(
            "Kolonnene som definerer kolonneoppsettet i Statistikkbanken. "
            "STAT_VAR kan bare brukes når aggregatet har flere enn ett tellepunkt."
        ),
    )
    subject: NonEmptyString = Field(
        description="Norsk tema på nivå 2 i menyhierarkiet."
    )
    subject_en: str | None = Field(
        default=None, alias="subject-en", description="Engelsk tema."
    )
    subject_kort: NonEmptyString = Field(
        alias="subject-kort", description="Statistikkbankens temakode."
    )
    subject_area: str = Field(
        alias="subject-area",
        description="Norsk fagområde på nivå 1 i menyhierarkiet.",
    )
    subject_code: NonEmptyString = Field(
        alias="subject-code",
        description="Fagområdets kode fra Statistikkbankens kodeverk.",
    )
    note: str | None = Field(
        default=None, description="Norsk merknad, gjerne med lenke til Om statistikken."
    )
    note_en: str | None = Field(
        default=None, alias="note-en", description="Engelsk merknad."
    )
    notex: str | None = Field(
        default=None,
        description="Norsk merknad som fremheves over den vanlige merknaden.",
    )
    notex_en: str | None = Field(
        default=None, alias="notex-en",
        description="Engelsk fremhevet merknad.",
    )
    discontinued: YesNo | None = Field(
        default=None,
        description="Om statistikken ikke lenger skal oppdateres: YES eller NO.",
    )
    official_statistics: YesNo | None = Field(
        default=None, alias="official-statistics",
        description="Om tabellen publiseres som offisiell statistikk: YES eller NO.",
    )
    sq: int = Field(
        default=1,
        description=(
            "Antall måltall i startvisningen. Positivt velger første N, "
            "negativt siste N, og 0 ingen."
        ),
    )
    ekstra_kontakter: list[Kontakt] = Field(
        alias="ekstra-kontakter",
        default_factory=list,
        description="Ekstra kontaktpunkter i tillegg til statistikkseksjonen.",
    )

    @model_validator(mode="after")
    def validate_subject_area_mapping(self) -> TableStatistikkbank:
        """Kontrollerer at fagområdekode og fagområde samsvarer."""
        if self.subject_code is None or self.subject_area is None:
            return self
        if _SUBJECT_CODE_TO_SUBJECT_AREA_MAPPING.get(self.subject_code) != self.subject_area:
            mapping = "\n".join(
                f"{code}: {area}" for code, area in _SUBJECT_CODE_TO_SUBJECT_AREA_MAPPING.items()
            )
            raise ConfigError(
                "subject-code og subject-area må følge mappingen:\n"
                f"{mapping}\nMottatt: {self.subject_code}: {self.subject_area}"
            )
        return self


class Variable(KolonneMetadata):
    statistikkbank: DimensionStatistikkbank = Field(
        default_factory=DimensionStatistikkbank,
        description="Statistikkbankens startvisningsinnstillinger for dimensjonen.",
    )


class Tellepunkt(KolonneMetadata):
    enhet: str | None = Field(
        default=None, description="Måltallets norske måleenhet, ikke innholdsbeskrivelsen."
    )
    enhet_en: str | None = Field(
        default=None, alias="enhet-en", description="Måltallets engelske måleenhet."
    )
    statistikkbank: MeasureStatistikkbank = Field(
        default_factory=MeasureStatistikkbank,
        description="Statistikkbankens innstillinger for måltallets visning og PX-eksport.",
    )


class YamlSqlPathPair(StrictModel):
    yaml: Path = Field(description="YAML filbane. Internt")
    sql: Path = Field(description="SQL filbane. Internet")


class Aggregate(StrictModel):
    statistikkbank: TableStatistikkbank = Field(
        description="Tabellens metadata og startvisningsinnstillinger for Statistikkbanken.",
    )
    ansvarlig_team: str | None = Field(
        default=None, alias="ansvarlig-team", description="Teamet som har ansvar for aggregatet."
    )
    id: AggregateId = Field(description="Aggregatets ID.")
    navn: str = Field(description="Navn på aggregatet.")
    navn_en: str|None = Field(alias="navn-en", description="Engelsk navn på aggregatet.", default=None)
    tabell: AggregateName = Field(
        description="Navn på småagregat, definerer <tabell>_PREPUB, <tabell>_META og <tabell>_KONTROLL."
    )
    referanse_tabell: OracleTableIdentifier = Field(
        alias="referanse-tabell",
        description="Kildetabellen som brukes til å hente metadata.",
    )
    innhold: str = Field(description="Beskrivelse av innholdet i aggregatet.")
    innhold_en: str|None = Field(
        alias="innhold-en",
        description="Engelsk beskrivelse av innholdet i aggregatet.",
        default=None
    )
    periodisering: Variable = Field(
        description="Kolonne med perioden dataene gjelder for."
    )
    inkrementell_strategi: IncrementalMode = Field(
        alias="inkrementell-strategi",
        description="Bestemmer hvordan perioder i påløpende data overskrives.",
    )
    tellepunkter: list[Tellepunkt] = Field(
        min_length=1,
        description="Måltallskolonnene som inneholder tellingen. Hver prikkes for seg.",
    )
    formula: NonEmptyString = Field(
        description=(
            "R-formelen som brukes til prikking. Må starte med ~ og bare inneholde "
            "kolonner fra variabler og periodisering, samt * + / : og parenteser."
        )
    )
    prikking: bool = Field(description="Angir om dataene skal prikkes.")
    saerskilt: bool = Field(
        description="Angir om særskilt behandling skal brukes ved prikking."
    )
    variabler: list[Variable] = Field(
        description="Dimensjonskolonner aggregatet fordeles på."
    )

    sporring_sql: NonEmptyString = Field(
        description=(
            "Sti til SQL-filen som henter data, relativt til mappen med "
            "hovedkonfigurasjonen. Internt."
        )
    )

    @field_validator("tabell")
    @classmethod
    def validate_derived_table_names(cls, value: str) -> str:
        """Sikrer at alle navngitte tabeller med suffiks er gyldige Oracle-navn."""
        if len(value) + len("_kontroll") > 128:
            raise ValueError(f"Må være et gyldig Oracle-navn, er: {value!r}")
        return value

    @field_validator("id", mode="wrap")
    @classmethod
    def allow_development_id(
        cls, value: Any, handler: ValidatorFunctionWrapHandler, info: ValidationInfo
    ) -> str:
        """Tillater utviklings-ID bare når brukeren uttrykkelig har valgt det."""
        if is_test_id(value) and (info.context or {}).get("ingen_id_validering"):
            return value
        return handler(value)

    @field_validator(*Metadata.model_fields.keys(), mode="before")
    @classmethod
    def normalize_metadata(cls, value: Any) -> Any:
        """Gjør tomme metadatafelt om til manglende verdier."""
        return value.strip() or None if isinstance(value, str) else value

    @property
    def prepub_tabell(self) -> str:
        """Navnet på tabellen/CSV-en med prikkede data."""
        return f"{self.tabell}_prepub"

    @property
    def kontroll_tabell(self) -> str:
        """Navnet på tabellen/CSV-en med kontrolldata for feilsøking."""
        return f"{self.tabell}_kontroll"

    @property
    def meta_tabell(self) -> str:
        """Navnet på tabellen med metadata om aggregatet; overskrives ved hver kjøring."""
        return f"{self.tabell}_meta"

    @field_validator("inkrementell_strategi", mode="before")
    @classmethod
    def validate_incremental_mode(cls, value: str) -> str:
        """Kontrollerer at inkrementell modus er støttet."""
        allowed = list(IncrementalMode)
        if value not in allowed:
            raise ConfigError(
                f"inkrementell-strategi må være én av {', '.join(sorted(allowed))}"
            )
        return value

    @field_validator("variabler")
    @classmethod
    def validate_variables(cls, value: list[Variable]) -> list[Variable]:
        """Krever minst én dimensjonsvariabel."""
        if not value:
            raise ConfigError("variabler må inneholde minst én variabel")
        return value

    @model_validator(mode="after")
    def validate_column_contract(self) -> Aggregate:
        """Kontrollerer dimensjoner, måltall og Statistikkbanken-oppsett."""
        variabel_columns = [variable.kolonne for variable in self.variabler]
        tellepunkt_columns = [tellepunkt.kolonne for tellepunkt in self.tellepunkter]
        if len(variabel_columns) != len(set(variabel_columns)):
            raise ConfigError("variabler kan ikke inneholde gjentatte kolonner")
        if len(tellepunkt_columns) != len(set(tellepunkt_columns)):
            raise ConfigError("tellepunkter kan ikke inneholde gjentatte kolonner")
        if self.periodisering.kolonne in variabel_columns:
            raise ConfigError("periodisering.kolonne kan ikke også være en variabel")
        if any(column in variabel_columns for column in tellepunkt_columns):
            raise ConfigError("tellepunkt kan ikke også være en variabel")
        if self.periodisering.kolonne in tellepunkt_columns:
            raise ConfigError("tellepunkt.kolonne kan ikke være periodisering.kolonne")
        if {"tellepunkt", "verdi"}.intersection(
            [self.periodisering.kolonne, *variabel_columns, *tellepunkt_columns]
        ):
            raise ConfigError("tellepunkt og verdi er reserverte kolonnenavn")

        # Stub/heading må være periodisering eller variabler, eller "statistikkvariabel"
        # kolonner må kun brukes i den ene eller den andre
        valid_layout_columns = {
            self.periodisering.kolonne,
            *variabel_columns,
        }
        has_multiple_tellepunkter = len(tellepunkt_columns) > 1
        if has_multiple_tellepunkter:
            valid_layout_columns.add("statistikkvariabel")
        stub_columns = self.statistikkbank.stub
        heading_columns = self.statistikkbank.heading
        for field in ("stub", "heading"):
            layout_columns = getattr(self.statistikkbank, field)
            if layout_columns is None:
                continue


            for column in layout_columns:
                if column in tellepunkt_columns:
                    raise ConfigError(
                        f"statistikkbank.{field} kan ikke inneholde tellepunkter. "
                        f"Ugyldig kolonne: {column!r}."
                    )

                if column not in valid_layout_columns:
                    if column == "statistikkvariabel" and not has_multiple_tellepunkter:
                        raise ConfigError(
                            f"statistikkbank.{field} kan ikke inneholde 'statistikkvariabel' "
                            "når aggregatet bare har ett tellepunkt."
                        )

                    allowed_columns = "periodisering eller variabler"
                    if has_multiple_tellepunkter:
                        allowed_columns += ", eller 'statistikkvariabel'"
                    raise ConfigError(
                        f"statistikkbank.{field} kan bare inneholde kolonner fra "
                        f"{allowed_columns}. "
                        f"Ugyldig kolonne: {column!r}."
                    )

                other_field = "heading" if field == "stub" else "stub"
                other_columns = heading_columns if field == "stub" else stub_columns
                if column in (other_columns or []):
                    raise ConfigError(
                        f"statistikkbank.{field} og statistikkbank.{other_field} kan ikke "
                        f"inneholde de samme kolonnene. Kolonnen {column!r} finnes i begge."
                    )

        if stub_columns is None and heading_columns is None:
            # Stub starter med periode; STAT_VAR trengs bare med flere tellepunkter.
            self.statistikkbank.stub = [self.periodisering.kolonne, *variabel_columns]
            self.statistikkbank.heading = (
                ["statistikkvariabel"] if has_multiple_tellepunkter else None
            )
        else:
            configured_columns = [*(stub_columns or []), *(heading_columns or [])]
            required_columns = [
                self.periodisering.kolonne,
                *variabel_columns,
            ]
            if has_multiple_tellepunkter:
                required_columns.append("statistikkvariabel")
            missing_columns = [
                column for column in required_columns if column not in configured_columns
            ]
            if missing_columns:
                missing = ", ".join(repr(column) for column in missing_columns)
                message = (
                    "statistikkbank.stub og statistikkbank.heading må samlet inneholde "
                    "periodiseringskolonnen og alle variabler"
                )
                if has_multiple_tellepunkter:
                    message += " og 'statistikkvariabel'"
                message += (
                    " når minst ett av feltene er angitt. Mangler: "
                    f"{missing}."
                )
                if (
                    stub_columns is not None
                    and heading_columns is None
                    and "statistikkvariabel" in missing_columns
                ):
                    message += (
                        " Bruk gjerne 'statistikkvariabel' som "
                        "statistikkbank.heading."
                    )
                raise ConfigError(message)

        return self

    @model_validator(mode="after")
    def validate_aggregate_name_parts(self) -> Aggregate:
        """Kontrollerer at aggregatnavnet samsvarer med statistikkbank og periodetype."""
        subject_code = self.statistikkbank.subject_code.lower()
        subject_kort = self.statistikkbank.subject_kort.lower()
        aggregate_name = self.tabell
        name_parts = self.tabell.split("_")
        msg_prefix = f"Aggregatnavn/filnavn '{aggregate_name}' må følge formatet 'ost_<subject-code>_<subject-kort>_<periode>_<fordeling>'."
        if name_parts[0] != "ost":
            raise ConfigError(
                f"{msg_prefix} Her startet det ikke med 'ost_'."
            )
        if len(name_parts) < 2 or name_parts[1] != subject_code:
            received = name_parts[1] if len(name_parts) > 1 else ""
            raise ConfigError(
                f"{msg_prefix}N subject-code er {received!r}, men "
                f"konfigurasjonsfilen angir {subject_code!r}."
            )
        if len(name_parts) < 3 or name_parts[2] != subject_kort:
            received = name_parts[2] if len(name_parts) > 2 else ""
            raise ConfigError(
                f"{msg_prefix} subject-kort er {received!r}, men "
                f"konfigurasjonsfilen angir {subject_kort!r}."
            )
        if len(name_parts) < 4:
            raise ConfigError(
                f"{msg_prefix} Aggregatnavnet mangler periodedel. Den må være én av "
                "aar, mnd, kvartal, uke eller dag."
            )

        period = name_parts[3]
        allowed_periods = {"aar", "mnd", "kvartal", "uke", "dag"}
        if period not in allowed_periods:
            raise ConfigError(
                f"{msg_prefix} Aggregatnavnets periodedel er {period!r}. Den må være én av "
                "aar, mnd, kvartal, uke eller dag."
            )

        distribution_parts = name_parts[4:]
        if not distribution_parts:
            raise ConfigError(
                f"{msg_prefix} Aggregatnavnet mangler fordelingsdel etter periodedelen {period!r}."
            )
        invalid_parts = [
            part for part in distribution_parts if not re.fullmatch(r"[a-z]+", part)
        ]
        if invalid_parts:
            raise ConfigError(
                f"{msg_prefix} Fordelingsdelen inneholder ugyldige identifikatorer "
                f"{invalid_parts!r}. Hver identifikator må bare inneholde "
                "små bokstaver a–z."
            )
        if distribution_parts != sorted(distribution_parts):
            raise ConfigError(
                f"{msg_prefix} Identifikatorene i fordelingsdelen må stå i alfabetisk rekkefølge. "
                f"Mottatt: {'_'.join(distribution_parts)!r}; forventet: "
                f"{'_'.join(sorted(distribution_parts))!r}."
            )
        return self

    @model_validator(mode="after")
    def validate_formula(self) -> Aggregate:
        """Kontrollerer formelsyntaks og at bare dimensjonskolonner brukes."""
        formula = self.formula.strip()
        if not formula.startswith("~"):
            raise ConfigError(f"formula '{formula}' må starte med ~")

        columns = {self.periodisering.kolonne, *(v.kolonne for v in self.variabler)}
        columns = {col.lower() for col in columns}
        expression = formula[1:]
        if not expression:
            raise ConfigError(f"formula '{formula}' må inneholde et uttrykk etter ~")
        if "~" in expression:
            raise ConfigError(f"formula '{formula}' kan ikke inneholde flere ~")
        if not re.fullmatch(r"[A-Za-z0-9_*+/:()\s]+", expression):
            raise ConfigError(f"formula '{formula}' inneholder ugyldige tegn. Bare kolonnenavn, operatorene * + / : og parenteser er tillatt.")
        
        tokens = re.findall(r"[A-Za-z0-9_]+|[*+/:()]", expression)
        expect_column = True
        parentheses = 0
        for token in tokens:
            if expect_column:
                if token == "(":
                    parentheses += 1
                elif token.lower() in columns:
                    expect_column = False
                else:
                    raise ConfigError(f"formula '{formula}' er ugyldig. Forventet kolonnenavn eller '(', men fikk: {token!r}.")
            elif token == ")" and parentheses:
                parentheses -= 1
            elif token in {"*", "+", "/", ":"}:
                expect_column = True
            else:
                raise ConfigError(f"formula '{formula}' er ugyldig. Forventet en av '*+/:)', men fikk: {token!r}.")
        if parentheses:
            raise ConfigError(f"formula '{formula}' er ugyldig. Ubalanserte parenteser i uttrykket..")
        if expect_column:
            raise ConfigError(f"formula '{formula}' er ugyldig. Uttrykket kan ikke slutte med en '*+/:'.")
        return self


class AggregateConfiguration(StrictModel):
    version: Literal[1] = Field(description="Versjon av aggregatkonfigurasjonens format.")
    definisjon: Aggregate = Field(description="Definisjonen av ett aggregat.")
