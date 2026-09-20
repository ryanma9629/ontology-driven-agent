from pathlib import Path

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.tbox import load_tbox


TBOX_PATH = Path("examples/bird-mini/financial/tbox.yaml")


def _tbox():
    return load_tbox(TBOX_PATH)


def test_financial_tbox_models_business_concepts_not_raw_table_names():
    tbox = _tbox()
    compile_semantic_catalog(tbox, "bird-mini-financial-test")

    assert set(tbox.object_types) == {
        "District",
        "Client",
        "Account",
        "AccountAuthorization",
        "PaymentCard",
        "Loan",
        "PaymentOrder",
        "AccountTransaction",
    }
    assert tbox.object_types["PaymentOrder"].source == "public.order"
    assert "a11" not in tbox.object_types["District"].properties
    assert "status" not in tbox.object_types["Loan"].properties
    assert tbox.object_types["Loan"].properties["recorded_performance_status"].visibility == "public"


def test_financial_tbox_preserves_customer_account_authorization_boundary():
    tbox = _tbox()
    authorization = tbox.object_types["AccountAuthorization"]

    assert authorization.links["client"].target == "Client"
    assert authorization.links["account"].target == "Account"
    assert authorization.properties["client_key"].visibility == "internal"
    assert authorization.properties["account_key"].visibility == "internal"
    authorization_roles = {value.value for value in authorization.properties["authorization_role"].values or []}
    assert {"owner", "authorized_user"} <= authorization_roles


def test_financial_tbox_normalizes_financial_codes_and_historical_loan_state():
    tbox = _tbox()

    account = tbox.object_types["Account"].properties
    transaction = tbox.object_types["AccountTransaction"].properties
    loan = tbox.object_types["Loan"].properties

    assert "after_transaction" in {value.value for value in account["statement_frequency"].values or []}
    assert "card_cash_withdrawal" in {value.value for value in transaction["transaction_channel"].values or []}
    assert "loan_payment" in {value.value for value in transaction["payment_purpose"].values or []}
    assert "active_with_recorded_debt" in {value.value for value in loan["recorded_performance_status"].values or []}
    assert "current credit" in tbox.rules["historically_recorded_problem_loan"].definition
    assert tbox.object_types["Loan"].links["account"].multiplicity.sources_per_target == "zero_or_one"
    assert tbox.object_types["Loan"].links["account"].inverse.name == "loan_contract"
