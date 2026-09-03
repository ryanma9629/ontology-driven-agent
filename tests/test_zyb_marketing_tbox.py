"""Regression coverage for the ZYB marketing demo ontology."""

from oda.tbox.loader import load_tbox


def test_customer_maximum_payroll_12m_is_a_monetary_metric() -> None:
    """Blank text values are made NULL before numeric use."""
    tbox = load_tbox("examples/zyb_marketing/tbox.yaml", strict=True)

    property_ = tbox.object_types["Customer"].properties["maximum_payroll_12m"]
    assert property_.type == "decimal"
    assert property_.source == "NULLIF(btrim(max_payroll_12m), '')::numeric"
    assert "preceding twelve months" in property_.description


def test_zyb_native_dates_are_not_reparsed_as_yyyy_mm_dd_strings() -> None:
    """The imported PostgreSQL A-Box stores business dates as native dates."""
    tbox = load_tbox("examples/zyb_marketing/tbox.yaml", strict=True)

    date_properties = [
        property_
        for object_type in tbox.object_types.values()
        for property_ in object_type.properties.values()
        if property_.type == "date"
    ]
    assert date_properties
    assert all("to_date(" not in (property_.source or "") for property_ in date_properties)


def test_zyb_integer_flags_compare_against_integer_literals() -> None:
    """The imported A-Box stores these customer and organization flags as integers."""
    tbox = load_tbox("examples/zyb_marketing/tbox.yaml", strict=True)

    assert tbox.object_types["Customer"].properties["is_payroll_customer"].source == "is_payroll_cust = 1"
    assert tbox.object_types["OrganizationUnit"].properties["is_site"].source == "is_site = 1"


def test_zyb_migrated_account_and_term_deposit_mappings_match_source_types() -> None:
    """The MySQL-imported A-Box uses a text account flag and term_id identity."""
    tbox = load_tbox("examples/zyb_marketing/tbox.yaml", strict=True)

    account = tbox.object_types["Account"].properties
    term_deposit = tbox.object_types["TermDepositHolding"].properties

    assert account["is_financial_account"].source == "fin_acct_flag = '1'"
    assert term_deposit["account_id"].source == "term_id::text"
    assert term_deposit["is_early_withdrawal"].source == "if_adv_withdraw = 1"


def test_customer_manager_is_a_bidirectional_business_object() -> None:
    """Customer ownership should resolve to the dedicated manager master table."""
    tbox = load_tbox("examples/zyb_marketing/tbox.yaml", strict=True)
    manager = tbox.object_types["CustomerManager"]
    customer = tbox.object_types["Customer"]

    assert manager.source == "zyb_marketing.t_cust_manager"
    assert manager.key.parts == ["manager_id"]
    assert manager.title == "manager_name"
    assert manager.properties["manager_id"].source == "mgr_no"
    assert customer.links["manager"].target == "CustomerManager"
    assert customer.links["manager"].cardinality == "N:1"
    assert customer.links["manager"].inverse == "customers"
    assert manager.links["customers"].target == "Customer"
    assert manager.links["customers"].cardinality == "1:N"
    assert manager.links["customers"].inverse == "manager"


def test_payroll_payment_keeps_the_payment_account_paths() -> None:
    """Salary-payment analysis needs a path from the payment record to accounts."""
    tbox = load_tbox("examples/zyb_marketing/tbox.yaml", strict=True)
    payment_links = tbox.object_types["PayrollPayment"].links
    account_links = tbox.object_types["Account"].links

    assert payment_links["receiving_account"].target == "Account"
    assert payment_links["receiving_account"].source.pairs[0].source_property == "receive_account_number"
    assert payment_links["receiving_account"].source.pairs[0].target_property == "account_number"
    assert account_links["received_payroll_payments"].target == "PayrollPayment"


def test_customer_transactions_are_not_limited_to_customer_initiated_payments() -> None:
    """The transaction source contains both debit and credit postings."""
    tbox = load_tbox("examples/zyb_marketing/tbox.yaml", strict=True)

    description = tbox.object_types["Customer"].links["bank_transactions"].description
    assert "posted to the customer's accounts" in description
