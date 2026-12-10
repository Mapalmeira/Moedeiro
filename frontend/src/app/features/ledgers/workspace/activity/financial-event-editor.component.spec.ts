import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiErrorService } from '../../../../core/api/api-error';
import { I18nService } from '../../../../core/i18n/i18n.service';
import { LedgerCategory } from '../../../../core/ledgers/ledger-categories.models';
import { LedgerAccount, LedgerCurrency } from '../../../../core/ledgers/ledger-entities.models';
import { FinancialEvent } from '../../../../core/ledgers/financial-events.models';
import { FinancialEventsService } from '../../../../core/ledgers/financial-events.service';
import { FinancialEventEditorComponent } from './financial-event-editor.component';

const currency: LedgerCurrency = { uuid: 'brl', name: 'Real', prefix: 'R$ ', suffix: null, decimal_places: 2, icon: 'lucide:Coins', color_code: '#21E683' };
const foreignCurrency: LedgerCurrency = { uuid: 'jpy', name: 'Yen', prefix: '¥ ', suffix: null, decimal_places: 0, icon: 'lucide:Coins', color_code: '#FF6B6B' };
const accounts: LedgerAccount[] = [
  { uuid: 'source', name: 'Source', note: null, currency_uuid: currency.uuid, icon: 'lucide:Wallet', color_code: '#21E683' },
  { uuid: 'destination', name: 'Destination', note: null, currency_uuid: currency.uuid, icon: 'lucide:Wallet', color_code: '#488DFC' },
  { uuid: 'foreign', name: 'Foreign', note: null, currency_uuid: foreignCurrency.uuid, icon: 'lucide:Wallet', color_code: '#FF6B6B' },
];
const categories: LedgerCategory[] = [
  { uuid: 'root', name: 'Casa', icon: 'lucide:House', color_code: '#21E683', parent_uuid: null },
  { uuid: 'child', name: 'Mercado', icon: 'lucide:ShoppingBasket', color_code: '#FFD51A', parent_uuid: 'root' },
];
const savedEvent: FinancialEvent = { uuid: 'event', occurred_at: 1_700_000_000, description: 'Saved', type: 'TRANSACTION', movements: [] };

describe('FinancialEventEditorComponent', () => {
  const events = { create: vi.fn(() => of(savedEvent)), update: vi.fn(() => of(savedEvent)) };
  let fixture: ComponentFixture<FinancialEventEditorComponent>;

  beforeEach(async () => {
    vi.clearAllMocks();
    await TestBed.configureTestingModule({
      imports: [FinancialEventEditorComponent],
      providers: [
        { provide: FinancialEventsService, useValue: events },
        { provide: ApiErrorService, useValue: { message: vi.fn(() => 'error') } },
        { provide: I18nService, useValue: { t: vi.fn((key: string) => key) } },
      ],
    }).compileComponents();
    fixture = TestBed.createComponent(FinancialEventEditorComponent);
    fixture.componentRef.setInput('ledgerUuid', 'ledger');
    fixture.componentRef.setInput('type', 'TRANSACTION');
    fixture.componentRef.setInput('accounts', accounts);
    fixture.componentRef.setInput('currencies', [currency, foreignCurrency]);
    fixture.componentRef.setInput('categories', categories);
    fixture.detectChanges();
  });

  it('uses the shared category path helper for nested option details', () => {
    expect(fixture.componentInstance.categoryOptions()).toEqual([
      expect.objectContaining({ value: 'root', label: 'Casa', detail: null }),
      expect.objectContaining({ value: 'child', label: 'Mercado', detail: 'Casa › Mercado' }),
    ]);
  });

  it('builds a transaction create payload in minor units', () => {
    const component = fixture.componentInstance;
    component.form.patchValue({
      description: 'Mercado', date: '2026-09-11', time: '12:30:00', account_uuid: 'source', category_uuid: 'child', amount: '12.34', direction: 'EXPENSE',
    });

    component.save();

    expect(events.create).toHaveBeenCalledWith('ledger', expect.objectContaining({
      type: 'TRANSACTION', description: 'Mercado', account_uuid: 'source', category_uuid: 'child', value: -1234, quantity: 1, item_name: null, fee: null,
    }));
  });

  it('builds an optional fee for a simple expense', () => {
    const component = fixture.componentInstance;
    component.form.patchValue({
      description: 'Mercado', date: '2026-09-11', time: '12:30:00', account_uuid: 'source', category_uuid: 'child', amount: '12.34', direction: 'EXPENSE',
      fee_enabled: true, fee_amount: '1.25', fee_category_uuid: 'root',
    });

    component.save();

    expect(events.create).toHaveBeenCalledWith('ledger', expect.objectContaining({
      type: 'TRANSACTION', value: -1234, fee: { category_uuid: 'root', value: -125 },
    }));
  });

  it('loads a simple expense fee from the special movement marker', () => {
    const existing: FinancialEvent = {
      uuid: 'existing-with-fee', occurred_at: 1_700_000_000, description: 'Old', type: 'TRANSACTION',
      movements: [
        { uuid: 'main', account_uuid: 'source', category_uuid: 'child', value: -500, quantity: 1, item_name: null, special_type: null },
        { uuid: 'fee', account_uuid: 'source', category_uuid: 'root', value: -125, quantity: 1, item_name: null, special_type: 'FEE' },
      ],
    };
    fixture.componentRef.setInput('event', existing);
    fixture.detectChanges();

    expect(fixture.componentInstance.form.getRawValue()).toEqual(expect.objectContaining({
      account_uuid: 'source', category_uuid: 'child', amount: '5.00', direction: 'EXPENSE',
      fee_enabled: true, fee_amount: '1.25', fee_category_uuid: 'root',
    }));
  });

  it('uses the update contract when editing an existing transaction', () => {
    const existing: FinancialEvent = {
      uuid: 'existing', occurred_at: 1_700_000_000, description: 'Old', type: 'TRANSACTION',
      movements: [{ uuid: 'movement', account_uuid: 'source', category_uuid: 'child', value: -500, quantity: 1, item_name: null, special_type: null }],
    };
    fixture.componentRef.setInput('event', existing);
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.form.patchValue({ description: 'Updated', date: '2026-09-11', time: '12:30:00', amount: '7.50', direction: 'EXPENSE' });

    component.save();

    expect(events.update).toHaveBeenCalledWith('ledger', 'existing', expect.objectContaining({
      type: 'TRANSACTION', description: 'Updated', account_uuid: 'source', category_uuid: 'child', value: -750,
    }));
    expect(events.create).not.toHaveBeenCalled();
  });

  it('builds a same-currency transfer payload without a destination amount input', () => {
    fixture.componentRef.setInput('type', 'ACCOUNT_TRANSFER');
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.form.patchValue({
      description: 'Transfer', date: '2026-09-11', time: '12:30:00', source_account_uuid: 'source', destination_account_uuid: 'destination',
      category_uuid: 'child', source_amount: '25.00', destination_amount: '', fee_enabled: false,
    });

    component.save();

    expect(events.create).toHaveBeenCalledWith('ledger', expect.objectContaining({
      type: 'ACCOUNT_TRANSFER', source_account_uuid: 'source', source_value: -2500,
      destination_account_uuid: 'destination', destination_value: 2500, source_category_uuid: 'child', destination_category_uuid: 'child', fee: null,
    }));
  });

  it('clears the transaction amount and fee when the account currency changes', () => {
    const component = fixture.componentInstance;
    component.form.patchValue({ account_uuid: 'source', amount: '12.34', fee_enabled: true, fee_amount: '1.25' });

    component.setControlValue('account_uuid', 'foreign');

    expect(component.form.getRawValue()).toEqual(expect.objectContaining({ amount: '', fee_amount: '' }));
  });

  it('keeps the transaction amount when the new account has the same currency', () => {
    const component = fixture.componentInstance;
    component.form.patchValue({ account_uuid: 'source', amount: '12.34' });

    component.setControlValue('account_uuid', 'destination');

    expect(component.form.controls.amount.value).toBe('12.34');
  });

  it('clears shopping list amounts when the account currency changes', () => {
    fixture.componentRef.setInput('type', 'SHOPPING_LIST');
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.form.controls.account_uuid.setValue('source');
    component.setMovementAmount(0, '3.50');

    component.setControlValue('account_uuid', 'foreign');

    expect(component.movements.at(0).controls.amount.value).toBe('');
  });

  it('clears only the source amount when the source currency changes', () => {
    fixture.componentRef.setInput('type', 'ACCOUNT_TRANSFER');
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.form.patchValue({ source_account_uuid: 'source', destination_account_uuid: 'destination', source_amount: '25.00', destination_amount: '25.00', fee_amount: '1.00' });

    component.setControlValue('source_account_uuid', 'foreign');

    expect(component.form.getRawValue()).toEqual(expect.objectContaining({ source_amount: '', destination_amount: '25.00', fee_amount: '1.00' }));
  });

  it('clears the destination amount and fee when the destination currency changes', () => {
    fixture.componentRef.setInput('type', 'ACCOUNT_TRANSFER');
    fixture.detectChanges();
    const component = fixture.componentInstance;
    component.form.patchValue({ source_account_uuid: 'source', destination_account_uuid: 'destination', source_amount: '25.00', destination_amount: '25.00', fee_amount: '1.00' });

    component.setControlValue('destination_account_uuid', 'foreign');

    expect(component.form.getRawValue()).toEqual(expect.objectContaining({ source_amount: '25.00', destination_amount: '', fee_amount: '' }));
  });

  function openTransfer(): FinancialEventEditorComponent {
    fixture.componentRef.setInput('type', 'ACCOUNT_TRANSFER');
    fixture.detectChanges();
    return fixture.componentInstance;
  }

  function feeSideSelector(): HTMLElement | null {
    return fixture.nativeElement.querySelector('[aria-label="activity.feeSide"]');
  }

  it('shows the fee side selector for a transfer fee', () => {
    const component = openTransfer();
    component.toggleFee();
    fixture.detectChanges();

    expect(feeSideSelector()).not.toBeNull();
  });

  it('hides the fee side selector for a transaction fee', () => {
    fixture.componentInstance.toggleFee();
    fixture.detectChanges();

    expect(feeSideSelector()).toBeNull();
  });

  it('charges a transfer fee to the destination by default', () => {
    const component = openTransfer();
    component.form.patchValue({
      description: 'Transfer', date: '2026-09-11', time: '12:30:00', source_account_uuid: 'source', destination_account_uuid: 'destination',
      category_uuid: 'child', source_amount: '25.00', fee_enabled: true, fee_amount: '1.00', fee_category_uuid: 'root',
    });

    component.save();

    expect(events.create).toHaveBeenCalledWith('ledger', expect.objectContaining({
      fee: { category_uuid: 'root', value: -100, side: 'DESTINATION' },
    }));
  });

  it('builds a source fee in the source account currency', () => {
    const component = openTransfer();
    component.form.patchValue({
      description: 'Transfer', date: '2026-09-11', time: '12:30:00', source_account_uuid: 'foreign', destination_account_uuid: 'source',
      category_uuid: 'child', source_amount: '1000', destination_amount: '35.00', fee_enabled: true, fee_side: 'SOURCE', fee_amount: '350', fee_category_uuid: 'root',
    });

    component.save();

    expect(events.create).toHaveBeenCalledWith('ledger', expect.objectContaining({
      fee: { category_uuid: 'root', value: -350, side: 'SOURCE' },
    }));
  });

  it('loads the fee side of a saved transfer from the fee account', () => {
    const existing: FinancialEvent = {
      uuid: 'transfer-with-source-fee', occurred_at: 1_700_000_000, description: 'Old', type: 'ACCOUNT_TRANSFER',
      movements: [
        { uuid: 'out', account_uuid: 'foreign', category_uuid: 'child', value: -1000, quantity: 1, item_name: null, special_type: null },
        { uuid: 'in', account_uuid: 'source', category_uuid: 'child', value: 3500, quantity: 1, item_name: null, special_type: null },
        { uuid: 'fee', account_uuid: 'foreign', category_uuid: 'root', value: -350, quantity: 1, item_name: null, special_type: 'FEE' },
      ],
    };
    fixture.componentRef.setInput('type', 'ACCOUNT_TRANSFER');
    fixture.componentRef.setInput('event', existing);
    fixture.detectChanges();

    expect(fixture.componentInstance.form.getRawValue()).toEqual(expect.objectContaining({ fee_side: 'SOURCE', fee_amount: '350' }));
  });

  it('clears the fee amount when the fee side changes currency', () => {
    const component = openTransfer();
    component.form.patchValue({ source_account_uuid: 'foreign', destination_account_uuid: 'source', fee_amount: '3.50' });

    component.setFeeSide('SOURCE');

    expect(component.form.controls.fee_amount.value).toBe('');
  });

  it('keeps the fee amount when both sides share a currency', () => {
    const component = openTransfer();
    component.form.patchValue({ source_account_uuid: 'source', destination_account_uuid: 'destination', fee_amount: '3.50' });

    component.setFeeSide('SOURCE');

    expect(component.form.controls.fee_amount.value).toBe('3.50');
  });

  it('clears a source fee when the source currency changes', () => {
    const component = openTransfer();
    component.form.patchValue({ source_account_uuid: 'source', destination_account_uuid: 'destination', fee_side: 'SOURCE', fee_amount: '1.00' });

    component.setControlValue('source_account_uuid', 'foreign');

    expect(component.form.controls.fee_amount.value).toBe('');
  });
});
