"""Regression coverage for the Berka credit and lending example ontology."""

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.tbox.loader import load_tbox
from oda.transport.web.app import load_demo_question_regions


def test_berka_tbox_is_strict_valid_and_keeps_authorization_as_an_object() -> None:
    tbox = load_tbox("examples/berka/tbox.yaml", strict=True)
    catalog = compile_semantic_catalog(tbox, "berka-test")

    assert tbox.version == 4
    assert set(tbox.object_types) == {
        "District", "Client", "Account", "AccountAuthorization", "PaymentCard",
        "Loan", "PaymentOrder", "AccountTransaction", "DistrictEconomicSnapshot",
    }
    assert catalog.navigation("Account", "account_authorizations").is_inverse
    assert catalog.navigation("Client", "account_authorizations").is_inverse
    assert tbox.object_types["AccountAuthorization"].properties["authorization_role"].visibility == "public"


def test_berka_models_regional_indicators_as_annual_snapshots() -> None:
    tbox = load_tbox("examples/berka/tbox.yaml", strict=True)

    district_properties = tbox.object_types["District"].properties
    assert {"unemployment_rate_1995", "unemployment_rate_1996", "crimes_1995", "crimes_1996"}.isdisjoint(
        district_properties
    )

    snapshot = tbox.object_types["DistrictEconomicSnapshot"]
    assert snapshot.source == "berka.district_economic_snapshot"
    assert snapshot.key.parts == ["district_id", "observed_year"]
    assert {"unemployment_rate", "crime_count", "crime_rate_per_1000_residents"} <= set(snapshot.properties)
    assert snapshot.links["district"].inverse.name == "economic_snapshots"


def test_berka_labels_loan_performance_as_historical_observation() -> None:
    tbox = load_tbox("examples/berka/tbox.yaml", strict=True)

    rule = tbox.rules["historically_recorded_problem_loan"]
    performance = tbox.object_types["Loan"].properties["recorded_performance_status"]

    assert "status" not in tbox.object_types["Loan"].properties
    assert {value.value for value in performance.values or []} == {
        "completed_without_recorded_problem",
        "completed_with_recorded_nonpayment",
        "active_without_recorded_problem",
        "active_with_recorded_debt",
    }
    assert rule.name == "Historically recorded problem loan"
    assert "historical" in rule.definition
    assert "current credit status" in rule.definition
    assert not tbox.object_types["Loan"].actions


def test_berka_distinguishes_client_home_from_account_servicing_district() -> None:
    tbox = load_tbox("examples/berka/tbox.yaml", strict=True)

    account_links = tbox.object_types["Account"].links
    assert "servicing_district" in account_links
    assert "district" not in account_links
    assert account_links["servicing_district"].inverse.name == "serviced_accounts"
    assert "branch" in account_links["servicing_district"].inverse.description.lower()
    assert account_links["servicing_district"].multiplicity.targets_per_source == "exactly_one"
    assert tbox.object_types["Client"].links["home_district"].target == "District"

    loan_account = tbox.object_types["Loan"].links["account"]
    assert loan_account.multiplicity.sources_per_target == "zero_or_one"
    assert loan_account.inverse.name == "loan_contract"


def test_berka_exposes_client_sex_and_actionable_district_context() -> None:
    tbox = load_tbox("examples/berka/tbox.yaml", strict=True)

    client_properties = tbox.object_types["Client"].properties
    assert client_properties["gender"].type == "enum"
    assert {value.value for value in client_properties["gender"].values or []} == {
        "female", "male",
    }
    assert "birth_number" not in client_properties

    district_properties = tbox.object_types["District"].properties
    assert district_properties["urban_population_pct"].type == "decimal"
    assert district_properties["entrepreneurs_per_1000_residents"].type == "int"
    assert district_properties["entrepreneurs_per_1000_residents"].source == "entrepreneurs_per_1000"


def test_berka_describes_branch_location_and_payment_orders_as_debits() -> None:
    tbox = load_tbox("examples/berka/tbox.yaml", strict=True)

    account = tbox.object_types["Account"]
    payment_order = tbox.object_types["PaymentOrder"]

    assert "branch" in account.links["servicing_district"].description.lower()
    assert "debit" in payment_order.description.lower()
    assert "debit" in payment_order.properties["amount"].description.lower()


def test_berka_exposes_transaction_business_categories_not_raw_czech_codes() -> None:
    tbox = load_tbox("examples/berka/tbox.yaml", strict=True)

    transaction_properties = tbox.object_types["AccountTransaction"].properties
    assert {"cash_flow_direction", "transaction_channel", "payment_purpose"} <= set(transaction_properties)
    assert {"direction", "operation", "purpose_code", "counterparty_bank_code", "counterparty_account_number"}.isdisjoint(
        transaction_properties
    )
    assert {value.value for value in transaction_properties["cash_flow_direction"].values or []} == {
        "credit", "debit", "unspecified",
    }
    assert {value.value for value in transaction_properties["transaction_channel"].values or []} == {
        "card_cash_withdrawal", "cash_deposit", "bank_transfer_in", "cash_withdrawal",
        "bank_transfer_out", "unspecified",
    }

    payment_order_properties = tbox.object_types["PaymentOrder"].properties
    assert "payment_purpose" in payment_order_properties
    assert {"purpose_code", "recipient_bank_code", "recipient_account_number"}.isdisjoint(
        payment_order_properties
    )


def test_berka_exposes_thirty_chinese_demo_questions_per_read_only_region() -> None:
    regions = load_demo_question_regions("examples/berka/tbox.yaml")

    assert [region["name"] for region in regions] == ["objective", "analysis"]
    for region in regions:
        questions = region["questions"]
        assert len(questions) == 30
        assert len({item["id"] for item in questions}) == 30
        assert all(any("\u4e00" <= char <= "\u9fff" for char in item["question"]) for item in questions)
