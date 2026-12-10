import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

from app.application.ledger.exceptions import AccountNotFoundError, CategoryNotFoundError, CurrencyNotFoundError, FinancialEventLimitReachedError, FinancialEventNotFoundError, FinancialEventTypeMismatchError, FinancialMovementNotFoundError, InvalidFinancialEventError, InvalidFinancialEventStructureError
from app.application.ledger.use_cases.financial_event import AccountTransferFee, FinancialEventFee, ShoppingListMovementInput, _simple_movements, _transfer_movements, count_financial_events, create_account_transfer_financial_event, create_shopping_list_financial_event, create_simple_financial_event, delete_financial_event, get_financial_event, list_financial_events_after, update_account_transfer_financial_event, update_shopping_list_financial_event, update_simple_financial_event
from app.domain.ledger.model.financial_event import FinancialEvent
from app.domain.ledger.model.financial_event_filter import FinancialEventFilter
from app.domain.ledger.model.financial_movement import FinancialMovement
from app.infrastructure.persistence.sqlite.database import SqliteDatabase
from app.infrastructure.persistence.sqlite.ledger.unit_of_work import SqliteLedgerUnitOfWork


SCHEMA_PATH = Path(__file__).resolve().parents[4] / "app/infrastructure/persistence/sqlite/ledger/schema/ledger_schema.sql"


class FinancialEventUseCasesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = TemporaryDirectory()
        self.database = SqliteDatabase.initialize(Path(self.temporary_directory.name) / "ledger.sqlite", SCHEMA_PATH)
        with self.open_ledger() as unit_of_work:
            unit_of_work.ledger_metadata_repository.create(uuid4(), 1, 10)
            self.real = unit_of_work.currency_repository.create("Real", "R$", None, 2, "lucide:CircleDollarSign", b"\x10\x20\x30")
            self.dollar = unit_of_work.currency_repository.create("Dolár", "$", None, 2, "lucide:CircleDollarSign", b"\x20\x30\x40")
            self.source = unit_of_work.account_repository.create("Checking", None, self.real.uuid, "lucide:WalletCards", b"\x30\x40\x50")
            self.destination = unit_of_work.account_repository.create("Savings", None, self.dollar.uuid, "lucide:PiggyBank", b"\x40\x50\x60")
            self.food = unit_of_work.category_repository.create("Food", "lucide:Utensils", b"\x50\x60\x70", None)
            self.transport = unit_of_work.category_repository.create("Transport", "lucide:Bus", b"\x60\x70\x80", None)
            self.fee = unit_of_work.category_repository.create("Fees", "lucide:ReceiptText", b"\x70\x80\x90", None)
            unit_of_work.commit()

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def open_ledger(self) -> SqliteLedgerUnitOfWork:
        return SqliteLedgerUnitOfWork(self.database)

    def create_simple(self, value: int = -100, occurred_at: int = 10):
        return create_simple_financial_event(self.open_ledger, occurred_at, "Lunch", self.source.uuid, self.food.uuid, value, 1, None)

    def test_create_simple_event_persists_exactly_one_movement(self) -> None:
        event = self.create_simple(250)

        self.assertEqual(event.type, "TRANSACTION")
        self.assertEqual(len(event.movements), 1)
        self.assertEqual(event.movements[0].account_uuid, self.source.uuid)
        self.assertEqual(event.movements[0].category_uuid, self.food.uuid)
        self.assertEqual(event.movements[0].value, 250)
        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_create_simple_expense_supports_a_tax_movement(self) -> None:
        event = create_simple_financial_event(
            self.open_ledger, 10, "Lunch", self.source.uuid, self.food.uuid, -100, 1, None, FinancialEventFee(self.fee.uuid, -5)
        )

        main = next(movement for movement in event.movements if movement.special_type is None)
        fee = next(movement for movement in event.movements if movement.special_type == "FEE")
        self.assertEqual((main.account_uuid, main.category_uuid, main.value), (self.source.uuid, self.food.uuid, -100))
        self.assertEqual((fee.account_uuid, fee.category_uuid, fee.value), (self.source.uuid, self.fee.uuid, -5))
        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_create_simple_income_rejects_a_fee(self) -> None:
        with self.assertRaises(InvalidFinancialEventError):
            create_simple_financial_event(
                self.open_ledger, 10, "Refund", self.source.uuid, self.food.uuid, 100, 1, None, FinancialEventFee(self.fee.uuid, -5)
            )

        self.assertEqual(self.list_events(), [])

    def test_creation_limit_can_be_reused_after_deletion(self) -> None:
        with patch("app.application.ledger.use_cases.financial_event.MAXIMUM_FINANCIAL_EVENTS", 1):
            event = self.create_simple()
            with self.assertRaises(FinancialEventLimitReachedError):
                self.create_simple(occurred_at=20)
            delete_financial_event(self.open_ledger, event.uuid)
            replacement = self.create_simple(occurred_at=30)

        self.assertEqual(self.list_events(), [replacement])

    def test_create_simple_event_rejects_zero_without_persisting_an_event(self) -> None:
        with self.assertRaises(InvalidFinancialEventError):
            self.create_simple(0)

        self.assertEqual(self.list_events(), [])

    def test_create_shopping_list_persists_expenses_on_one_account(self) -> None:
        event = create_shopping_list_financial_event(
            self.open_ledger,
            20,
            "Groceries",
            self.source.uuid,
            [ShoppingListMovementInput(self.food.uuid, -100, 2, "Rice"), ShoppingListMovementInput(self.transport.uuid, -50, 1, "Delivery")],
        )

        self.assertEqual(event.type, "SHOPPING_LIST")
        self.assertEqual({movement.account_uuid for movement in event.movements}, {self.source.uuid})
        self.assertEqual({movement.category_uuid for movement in event.movements}, {self.food.uuid, self.transport.uuid})
        self.assertEqual({movement.value for movement in event.movements}, {-100, -50})
        self.assertEqual({movement.quantity for movement in event.movements}, {1, 2})

    def test_create_shopping_list_rejects_empty_or_non_expense_movements(self) -> None:
        for movements in ([], [ShoppingListMovementInput(self.food.uuid, 100, 1, "Refund")], [ShoppingListMovementInput(self.food.uuid, 0, 1, None)], [ShoppingListMovementInput(self.food.uuid, -10, 0, None)]):
            with self.subTest(movements=movements):
                with self.assertRaises((InvalidFinancialEventError, ValidationError)):
                    create_shopping_list_financial_event(self.open_ledger, 20, "Groceries", self.source.uuid, movements)

        self.assertEqual(self.list_events(), [])

    def test_create_shopping_list_rejects_more_than_three_hundred_movements(self) -> None:
        movements = [ShoppingListMovementInput(self.food.uuid, -10, 1, None)] * 301

        with self.assertRaises(InvalidFinancialEventError):
            create_shopping_list_financial_event(self.open_ledger, 20, "Groceries", self.source.uuid, movements)

        self.assertEqual(self.list_events(), [])

    def test_create_account_transfer_supports_different_currencies_and_destination_fee(self) -> None:
        event = create_account_transfer_financial_event(
            self.open_ledger,
            30,
            "Exchange",
            self.source.uuid,
            self.transport.uuid,
            -1000,
            self.destination.uuid,
            self.food.uuid,
            180,
            AccountTransferFee(self.fee.uuid, -5),
        )

        self.assertEqual(event.type, "ACCOUNT_TRANSFER")
        self.assertEqual({(movement.account_uuid, movement.category_uuid, movement.value) for movement in event.movements}, {
            (self.source.uuid, self.transport.uuid, -1000),
            (self.destination.uuid, self.fee.uuid, -5),
            (self.destination.uuid, self.food.uuid, 180),
        })
        self.assertEqual({movement.quantity for movement in event.movements}, {1})
        self.assertEqual([movement.special_type for movement in event.movements].count("FEE"), 1)

    def create_transfer(self, fee: AccountTransferFee | None):
        return create_account_transfer_financial_event(
            self.open_ledger, 30, "Exchange", self.source.uuid, self.transport.uuid, -1000, self.destination.uuid, self.food.uuid, 180, fee
        )

    def update_transfer(self, event_uuid, source_account_uuid, destination_account_uuid, fee: AccountTransferFee | None):
        return update_account_transfer_financial_event(
            self.open_ledger, event_uuid, 31, "Exchange", source_account_uuid, self.transport.uuid, -1000, destination_account_uuid, self.food.uuid, 180, fee
        )

    def test_create_account_transfer_places_a_source_fee_on_the_source_account(self) -> None:
        event = self.create_transfer(AccountTransferFee(self.fee.uuid, -5, "SOURCE"))

        fee = next(movement for movement in event.movements if movement.special_type == "FEE")
        self.assertEqual((fee.account_uuid, fee.category_uuid, fee.value), (self.source.uuid, self.fee.uuid, -5))
        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_account_transfer_fee_defaults_to_the_destination_account(self) -> None:
        event = self.create_transfer(AccountTransferFee(self.fee.uuid, -5))

        fee = next(movement for movement in event.movements if movement.special_type == "FEE")
        self.assertEqual(fee.account_uuid, self.destination.uuid)

    def test_update_transfer_moves_an_existing_fee_to_the_source_account(self) -> None:
        event = self.create_transfer(AccountTransferFee(self.fee.uuid, -5, "DESTINATION"))
        original_fee = next(movement for movement in event.movements if movement.special_type == "FEE")

        updated = self.update_transfer(event.uuid, self.source.uuid, self.destination.uuid, AccountTransferFee(self.fee.uuid, -5, "SOURCE"))

        fee = next(movement for movement in updated.movements if movement.special_type == "FEE")
        self.assertEqual((fee.uuid, fee.account_uuid), (original_fee.uuid, self.source.uuid))

    def test_update_transfer_keeps_a_source_fee_on_the_new_source_account(self) -> None:
        event = self.create_transfer(AccountTransferFee(self.fee.uuid, -5, "SOURCE"))

        updated = self.update_transfer(event.uuid, self.destination.uuid, self.source.uuid, AccountTransferFee(self.fee.uuid, -5, "SOURCE"))

        fee = next(movement for movement in updated.movements if movement.special_type == "FEE")
        self.assertEqual(fee.account_uuid, self.destination.uuid)

    def test_update_transfer_removes_a_source_fee(self) -> None:
        event = self.create_transfer(AccountTransferFee(self.fee.uuid, -5, "SOURCE"))

        updated = self.update_transfer(event.uuid, self.source.uuid, self.destination.uuid, None)

        self.assertEqual([movement.special_type for movement in updated.movements], [None, None])

    def test_create_account_transfer_rejects_invalid_accounts_and_signs(self) -> None:
        invalid_values = (
            (self.source.uuid, -100, self.source.uuid, 100, None),
            (self.source.uuid, 100, self.destination.uuid, 100, None),
            (self.source.uuid, -100, self.destination.uuid, -100, None),
            (self.source.uuid, -100, self.destination.uuid, 100, AccountTransferFee(self.fee.uuid, 5)),
        )
        for source_account_uuid, source_value, destination_account_uuid, destination_value, fee in invalid_values:
            with self.subTest(source_value=source_value, destination_value=destination_value, fee=fee):
                with self.assertRaises(InvalidFinancialEventError):
                    create_account_transfer_financial_event(
                        self.open_ledger,
                        30,
                        "Exchange",
                        source_account_uuid,
                        self.transport.uuid,
                        source_value,
                        destination_account_uuid,
                        self.food.uuid,
                        destination_value,
                        fee,
                    )

        self.assertEqual(self.list_events(), [])

    def test_creation_rejects_unknown_accounts_and_categories_atomically(self) -> None:
        operations = (
            lambda: create_simple_financial_event(self.open_ledger, 10, "Missing account", uuid4(), self.food.uuid, -10, 1, None),
            lambda: create_simple_financial_event(self.open_ledger, 10, "Missing category", self.source.uuid, uuid4(), -10, 1, None),
            lambda: create_shopping_list_financial_event(self.open_ledger, 10, "Missing item category", self.source.uuid, [ShoppingListMovementInput(self.food.uuid, -10, 1, None), ShoppingListMovementInput(uuid4(), -20, 1, None)]),
        )
        expected_errors = (AccountNotFoundError, CategoryNotFoundError, CategoryNotFoundError)

        for operation, expected_error in zip(operations, expected_errors, strict=True):
            with self.subTest(expected_error=expected_error):
                with self.assertRaises(expected_error):
                    operation()

        self.assertEqual(self.list_events(), [])

    def test_list_after_applies_filters_and_direction(self) -> None:
        first = self.create_simple(-100, 10)
        second = self.create_simple(-200, 20)
        transfer = create_account_transfer_financial_event(
            self.open_ledger,
            30,
            "Transfer",
            self.source.uuid,
            self.transport.uuid,
            -300,
            self.destination.uuid,
            self.food.uuid,
            50,
            None,
        )

        filters = FinancialEventFilter(from_timestamp=0, to_timestamp=40, account_uuid=self.destination.uuid)

        self.assertEqual(list_financial_events_after(self.open_ledger, 1, False, filters, None, None), [transfer])
        self.assertEqual(list_financial_events_after(self.open_ledger, 200, True, FinancialEventFilter(from_timestamp=0, to_timestamp=25), None, None), [first, second])

    def test_event_listing_and_count_reject_an_unknown_currency(self) -> None:
        filters = FinancialEventFilter(from_timestamp=0, to_timestamp=100, currency_uuid=uuid4())

        with self.assertRaises(CurrencyNotFoundError):
            list_financial_events_after(self.open_ledger, 10, True, filters, None, None)
        with self.assertRaises(CurrencyNotFoundError):
            count_financial_events(self.open_ledger, filters)

    def test_count_returns_the_number_of_matching_events(self) -> None:
        self.create_simple(-100, 10)
        self.create_simple(-200, 20)

        count = count_financial_events(
            self.open_ledger,
            FinancialEventFilter(from_timestamp=0, to_timestamp=20),
        )

        self.assertEqual(count, 1)

    def test_update_simple_event_changes_its_editable_structure_including_account(self) -> None:
        event = self.create_simple()
        movement = event.movements[0]

        updated = update_simple_financial_event(self.open_ledger, event.uuid, 50, "Dinner", self.destination.uuid, self.transport.uuid, 250, 2, "Refund")

        self.assertEqual(updated.occurred_at, 50)
        self.assertEqual(updated.description, "Dinner")
        self.assertEqual(updated.type, event.type)
        self.assertEqual(len(updated.movements), 1)
        self.assertEqual(updated.movements[0].uuid, movement.uuid)
        self.assertEqual(updated.movements[0].account_uuid, self.destination.uuid)
        self.assertEqual(updated.movements[0].category_uuid, self.transport.uuid)
        self.assertEqual(updated.movements[0].value, 250)
        self.assertEqual(updated.movements[0].quantity, 2)
        self.assertEqual(updated.movements[0].item_name, "Refund")
        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), updated)

    def test_update_simple_expense_can_add_change_and_remove_a_tax_movement(self) -> None:
        event = self.create_simple()
        main = event.movements[0]

        with_fee = update_simple_financial_event(
            self.open_ledger, event.uuid, 20, "Lunch with fee", self.destination.uuid, self.transport.uuid, -200, 1, None, FinancialEventFee(self.fee.uuid, -10)
        )
        fee = next(movement for movement in with_fee.movements if movement.special_type == "FEE")
        self.assertEqual(next(movement for movement in with_fee.movements if movement.special_type is None).uuid, main.uuid)
        self.assertEqual((fee.account_uuid, fee.category_uuid, fee.value), (self.destination.uuid, self.fee.uuid, -10))

        changed_fee = update_simple_financial_event(
            self.open_ledger, event.uuid, 21, "Changed fee", self.source.uuid, self.food.uuid, -300, 1, None, FinancialEventFee(self.transport.uuid, -7)
        )
        changed = next(movement for movement in changed_fee.movements if movement.special_type == "FEE")
        self.assertEqual(changed.uuid, fee.uuid)
        self.assertEqual((changed.account_uuid, changed.category_uuid, changed.value), (self.source.uuid, self.transport.uuid, -7))

        without_fee = update_simple_financial_event(
            self.open_ledger, event.uuid, 22, "No fee", self.source.uuid, self.food.uuid, 300, 1, None
        )
        self.assertEqual(len(without_fee.movements), 1)
        self.assertIsNone(without_fee.movements[0].special_type)
        self.assertEqual(without_fee.movements[0].value, 300)

    def test_update_shopping_list_updates_its_account_and_replaces_movements(self) -> None:
        event = create_shopping_list_financial_event(
            self.open_ledger,
            20,
            "Groceries",
            self.source.uuid,
            [ShoppingListMovementInput(self.food.uuid, -100, 1, "Rice"), ShoppingListMovementInput(self.transport.uuid, -50, 1, "Delivery")],
        )
        retained, removed = event.movements

        updated = update_shopping_list_financial_event(
            self.open_ledger,
            event.uuid,
            25,
            "Market",
            self.destination.uuid,
            [ShoppingListMovementInput(self.transport.uuid, -120, 3, "Beans", retained.uuid), ShoppingListMovementInput(self.food.uuid, -30, 2, "Milk")],
        )

        self.assertEqual(updated.occurred_at, 25)
        self.assertEqual(updated.description, "Market")
        self.assertEqual(len(updated.movements), 2)
        self.assertEqual({movement.account_uuid for movement in updated.movements}, {self.destination.uuid})
        self.assertIn((retained.uuid, self.transport.uuid, -120, 3, "Beans"), {(movement.uuid, movement.category_uuid, movement.value, movement.quantity, movement.item_name) for movement in updated.movements})
        self.assertNotIn(removed.uuid, {movement.uuid for movement in updated.movements})
        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), updated)

    def test_update_transfer_changes_accounts_and_can_add_update_then_remove_destination_fee(self) -> None:
        event = create_account_transfer_financial_event(
            self.open_ledger,
            30,
            "Exchange",
            self.source.uuid,
            self.transport.uuid,
            -1000,
            self.destination.uuid,
            self.food.uuid,
            180,
            None,
        )
        source = next(movement for movement in event.movements if movement.value < 0)
        destination = next(movement for movement in event.movements if movement.value > 0)

        with_fee = update_account_transfer_financial_event(
            self.open_ledger,
            event.uuid,
            31,
            "Updated exchange",
            self.destination.uuid,
            self.food.uuid,
            -1100,
            self.source.uuid,
            self.transport.uuid,
            190,
            AccountTransferFee(self.fee.uuid, -4),
        )

        self.assertEqual(len(with_fee.movements), 3)
        self.assertIn((source.uuid, self.destination.uuid, self.food.uuid, -1100), {(movement.uuid, movement.account_uuid, movement.category_uuid, movement.value) for movement in with_fee.movements})
        self.assertIn((destination.uuid, self.source.uuid, self.transport.uuid, 190), {(movement.uuid, movement.account_uuid, movement.category_uuid, movement.value) for movement in with_fee.movements})
        fee = next(movement for movement in with_fee.movements if movement.uuid not in {source.uuid, destination.uuid})
        self.assertEqual((fee.account_uuid, fee.category_uuid, fee.value), (self.source.uuid, self.fee.uuid, -4))

        changed_fee = update_account_transfer_financial_event(
            self.open_ledger,
            event.uuid,
            32,
            "Changed fee",
            self.destination.uuid,
            self.food.uuid,
            -1100,
            self.source.uuid,
            self.transport.uuid,
            190,
            AccountTransferFee(self.transport.uuid, -7),
        )

        self.assertIn((fee.uuid, self.source.uuid, self.transport.uuid, -7), {(movement.uuid, movement.account_uuid, movement.category_uuid, movement.value) for movement in changed_fee.movements})

        without_fee = update_account_transfer_financial_event(
            self.open_ledger,
            event.uuid,
            33,
            "No fee",
            self.destination.uuid,
            self.food.uuid,
            -1100,
            self.source.uuid,
            self.transport.uuid,
            190,
            None,
        )

        self.assertEqual(len(without_fee.movements), 2)
        self.assertNotIn(fee.uuid, {movement.uuid for movement in without_fee.movements})
        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), without_fee)

    def test_update_rejects_a_payload_for_another_event_type(self) -> None:
        event = self.create_simple()

        with self.assertRaises(FinancialEventTypeMismatchError):
            update_shopping_list_financial_event(self.open_ledger, event.uuid, 20, "Wrong type", self.source.uuid, [ShoppingListMovementInput(self.food.uuid, -10, 1, None)])

        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_update_shopping_list_rejects_a_movement_from_another_event_atomically(self) -> None:
        event = create_shopping_list_financial_event(self.open_ledger, 20, "First", self.source.uuid, [ShoppingListMovementInput(self.food.uuid, -100, 1, "Rice")])
        other = create_shopping_list_financial_event(self.open_ledger, 21, "Other", self.source.uuid, [ShoppingListMovementInput(self.food.uuid, -50, 1, "Milk")])

        with self.assertRaises(FinancialMovementNotFoundError):
            update_shopping_list_financial_event(self.open_ledger, event.uuid, 30, "Changed", self.source.uuid, [ShoppingListMovementInput(self.transport.uuid, -1, 1, None, other.movements[0].uuid)])

        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)
        self.assertEqual(get_financial_event(self.open_ledger, other.uuid), other)

    def test_update_shopping_list_rejects_more_than_three_hundred_movements_atomically(self) -> None:
        event = create_shopping_list_financial_event(self.open_ledger, 20, "Original", self.source.uuid, [ShoppingListMovementInput(self.food.uuid, -100, 1, "Rice")])

        with self.assertRaises(InvalidFinancialEventError):
            update_shopping_list_financial_event(
                self.open_ledger,
                event.uuid,
                30,
                "Too large",
                self.source.uuid,
                [ShoppingListMovementInput(self.food.uuid, -100, 1, "Rice", event.movements[0].uuid)] * 301,
            )

        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_update_shopping_list_rejects_duplicate_movement_identifiers(self) -> None:
        event = create_shopping_list_financial_event(
            self.open_ledger,
            20,
            "Original",
            self.source.uuid,
            [ShoppingListMovementInput(self.food.uuid, -100, 1, "Rice")],
        )
        duplicate = ShoppingListMovementInput(self.food.uuid, -50, 1, "Beans", event.movements[0].uuid)

        with self.assertRaises(InvalidFinancialEventError):
            update_shopping_list_financial_event(self.open_ledger, event.uuid, 30, "Changed", self.source.uuid, [duplicate, duplicate])

        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_update_shopping_list_rejects_corrupted_persisted_structure(self) -> None:
        with self.open_ledger() as unit_of_work:
            positive_event = unit_of_work.financial_event_repository.create(20, "Positive", "SHOPPING_LIST")
            positive_movement = unit_of_work.financial_movement_repository.create(
                positive_event.uuid, self.source.uuid, self.food.uuid, 10, None, 1
            )
            split_event = unit_of_work.financial_event_repository.create(21, "Split", "SHOPPING_LIST")
            first = unit_of_work.financial_movement_repository.create(split_event.uuid, self.source.uuid, self.food.uuid, -10, None, 1)
            second = unit_of_work.financial_movement_repository.create(split_event.uuid, self.destination.uuid, self.food.uuid, -20, None, 1)
            unit_of_work.commit()

        cases = (
            (positive_event.uuid, positive_movement.uuid),
            (split_event.uuid, first.uuid),
        )
        for event_uuid, movement_uuid in cases:
            with self.subTest(event_uuid=event_uuid), self.assertRaises(InvalidFinancialEventStructureError):
                update_shopping_list_financial_event(
                    self.open_ledger,
                    event_uuid,
                    30,
                    "Changed",
                    self.source.uuid,
                    [ShoppingListMovementInput(self.food.uuid, -10, 1, None, movement_uuid)],
                )

        self.assertEqual(len(get_financial_event(self.open_ledger, split_event.uuid).movements), 2)

    def test_update_transfer_without_a_fee_keeps_it_without_a_fee(self) -> None:
        event = create_account_transfer_financial_event(
            self.open_ledger,
            30,
            "Transfer",
            self.source.uuid,
            self.transport.uuid,
            -100,
            self.destination.uuid,
            self.food.uuid,
            20,
            None,
        )

        updated = update_account_transfer_financial_event(
            self.open_ledger,
            event.uuid,
            31,
            "Updated",
            self.source.uuid,
            self.transport.uuid,
            -110,
            self.destination.uuid,
            self.food.uuid,
            21,
            None,
        )

        self.assertEqual(len(updated.movements), 2)
        self.assertNotIn("FEE", [movement.special_type for movement in updated.movements])

    def test_update_rejects_invalid_or_unknown_events_atomically(self) -> None:
        event = self.create_simple()

        with self.assertRaises(ValidationError):
            update_simple_financial_event(self.open_ledger, event.uuid, 20, "", self.source.uuid, self.transport.uuid, -20, 1, None)
        with self.assertRaises(ValidationError):
            update_simple_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, self.transport.uuid, -20, 0, None)
        with self.assertRaises(AccountNotFoundError):
            update_simple_financial_event(self.open_ledger, event.uuid, 20, "Changed", uuid4(), self.transport.uuid, -20, 1, None)
        with self.assertRaises(CategoryNotFoundError):
            update_simple_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, uuid4(), -20, 1, None)
        with self.assertRaises(FinancialEventNotFoundError):
            update_simple_financial_event(self.open_ledger, uuid4(), 20, "Missing", self.source.uuid, self.food.uuid, -20, 1, None)

        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_update_rejects_invalid_values_before_writing(self) -> None:
        event = self.create_simple()
        invalid_updates = (
            lambda: update_simple_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, self.food.uuid, 0, 1, None),
            lambda: update_simple_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, self.food.uuid, -10, 1, None, FinancialEventFee(self.fee.uuid, 1)),
            lambda: update_shopping_list_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, []),
            lambda: update_shopping_list_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, [ShoppingListMovementInput(self.food.uuid, 1, 1, None)]),
            lambda: update_account_transfer_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, self.food.uuid, -10, self.source.uuid, self.transport.uuid, 10, None),
            lambda: update_account_transfer_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, self.food.uuid, 0, self.destination.uuid, self.transport.uuid, 10, None),
            lambda: update_account_transfer_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, self.food.uuid, -10, self.destination.uuid, self.transport.uuid, 0, None),
            lambda: update_account_transfer_financial_event(self.open_ledger, event.uuid, 20, "Changed", self.source.uuid, self.food.uuid, -10, self.destination.uuid, self.transport.uuid, 10, AccountTransferFee(self.fee.uuid, 1)),
        )
        for update in invalid_updates:
            with self.subTest(update=update), self.assertRaises(InvalidFinancialEventError):
                update()

        self.assertEqual(get_financial_event(self.open_ledger, event.uuid), event)

    def test_structure_guards_reject_corrupted_simple_and_transfer_events(self) -> None:
        event_uuid = uuid4()
        main = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.source.uuid, category_uuid=self.food.uuid, value=-10)
        income = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.destination.uuid, category_uuid=self.transport.uuid, value=10)
        fee = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.destination.uuid, category_uuid=self.fee.uuid, value=-1, special_type="FEE")

        invalid_simple_events = (
            FinancialEvent(uuid=event_uuid, occurred_at=10, description="Broken", type="TRANSACTION", movements=[main, income]),
            FinancialEvent(uuid=event_uuid, occurred_at=10, description="Broken", type="TRANSACTION", movements=[income, fee]),
        )
        invalid_transfer_events = (
            FinancialEvent(uuid=event_uuid, occurred_at=10, description="Broken", type="ACCOUNT_TRANSFER", movements=[main]),
            FinancialEvent(uuid=event_uuid, occurred_at=10, description="Broken", type="ACCOUNT_TRANSFER", movements=[income, FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.source.uuid, category_uuid=self.food.uuid, value=20)]),
            FinancialEvent(uuid=event_uuid, occurred_at=10, description="Broken", type="ACCOUNT_TRANSFER", movements=[main, FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.source.uuid, category_uuid=self.transport.uuid, value=10)]),
            FinancialEvent(uuid=event_uuid, occurred_at=10, description="Broken", type="ACCOUNT_TRANSFER", movements=[main, income, FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.destination.uuid, category_uuid=self.fee.uuid, value=1, special_type="FEE")]),
        )
        for event in invalid_simple_events:
            with self.subTest(event=event), self.assertRaises(InvalidFinancialEventStructureError):
                _simple_movements(event)
        for event in invalid_transfer_events:
            with self.subTest(event=event), self.assertRaises(InvalidFinancialEventStructureError):
                _transfer_movements(event)

    def test_transfer_structure_guard_accepts_a_fee_on_the_source_account(self) -> None:
        event_uuid = uuid4()
        source = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.source.uuid, category_uuid=self.food.uuid, value=-10)
        destination = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.destination.uuid, category_uuid=self.food.uuid, value=10)
        fee = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.source.uuid, category_uuid=self.fee.uuid, value=-1, special_type="FEE")
        event = FinancialEvent(uuid=event_uuid, occurred_at=10, description="Transfer", type="ACCOUNT_TRANSFER", movements=[source, destination, fee])

        self.assertEqual(_transfer_movements(event), (source, destination, fee))

    def test_transfer_structure_guard_rejects_a_fee_outside_the_transfer_accounts(self) -> None:
        with self.open_ledger() as unit_of_work:
            other = unit_of_work.account_repository.create("Other", None, self.real.uuid, "lucide:Wallet", b"\x80\x90\xa0")
            unit_of_work.commit()
        event_uuid = uuid4()
        source = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.source.uuid, category_uuid=self.food.uuid, value=-10)
        destination = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=self.destination.uuid, category_uuid=self.food.uuid, value=10)
        fee = FinancialMovement(uuid=uuid4(), financial_event_uuid=event_uuid, account_uuid=other.uuid, category_uuid=self.fee.uuid, value=-1, special_type="FEE")
        event = FinancialEvent(uuid=event_uuid, occurred_at=10, description="Transfer", type="ACCOUNT_TRANSFER", movements=[source, destination, fee])

        with self.assertRaises(InvalidFinancialEventStructureError):
            _transfer_movements(event)

    def test_delete_removes_the_event_and_its_movements(self) -> None:
        event = self.create_simple()

        self.assertIsNone(delete_financial_event(self.open_ledger, event.uuid))

        with self.assertRaises(FinancialEventNotFoundError):
            get_financial_event(self.open_ledger, event.uuid)
        with self.open_ledger() as unit_of_work:
            self.assertIsNone(unit_of_work.financial_event_repository.get(event.uuid))

    def test_get_and_delete_reject_unknown_events(self) -> None:
        for operation in (
            lambda: get_financial_event(self.open_ledger, uuid4()),
            lambda: delete_financial_event(self.open_ledger, uuid4()),
        ):
            with self.subTest(operation=operation):
                with self.assertRaises(FinancialEventNotFoundError):
                    operation()

    def list_events(self):
        return list_financial_events_after(self.open_ledger, 200, True, FinancialEventFilter(from_timestamp=0, to_timestamp=100), None, None)
