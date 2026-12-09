import { beforeEach, describe, expect, it } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { mount, flushPromises } from '@vue/test-utils'
import EditScanning from '~/components/documentRecord/EditScanning.vue'
import { mockedI18n } from '~~/tests/test-utils/mockedi18n'
import { useBcrosDocuments } from '~/stores/documents'
import { useDocuments } from '~/composables/useDocuments'
import {
  digitsOnly,
  formatAccessionNumber,
  isValidAccessionNumber,
  isValidAccessionNumberEdit,
  isValidBatchId,
  maskAccessionNumber,
  stripAccessionNumber
} from '~/utils/scanningHelper'

describe('Accession number and batch ID helpers', () => {
  it('formats a 10 digit accession number as dd-dddd-dddd and shows other values as they are', () => {
    expect(formatAccessionNumber('5522220028')).toBe('55-2222-0028')
    expect(formatAccessionNumber('55-2222-0028')).toBe('55-2222-0028')
    expect(formatAccessionNumber('552222')).toBe('552222')
    expect(formatAccessionNumber('LEGACY-1')).toBe('LEGACY-1')
    expect(formatAccessionNumber(undefined)).toBe('')
  })

  it('masks an accession number as it is typed', () => {
    expect(maskAccessionNumber('')).toBe('')
    expect(maskAccessionNumber('1')).toBe('1')
    expect(maskAccessionNumber('11')).toBe('11')
    expect(maskAccessionNumber('111')).toBe('11-1')
    expect(maskAccessionNumber('111111')).toBe('11-1111')
    expect(maskAccessionNumber('1111111')).toBe('11-1111-1')
    expect(maskAccessionNumber('1111111111')).toBe('11-1111-1111')
    expect(maskAccessionNumber('11-1111-11112')).toBe('11-1111-1111')
    expect(maskAccessionNumber('11a')).toBe('11')
  })

  it('removes dashes from an accession number', () => {
    expect(stripAccessionNumber('55-2222-0028')).toBe('5522220028')
  })

  it('validates accession numbers', () => {
    expect(isValidAccessionNumber('')).toBe(true)
    expect(isValidAccessionNumber(undefined)).toBe(true)
    expect(isValidAccessionNumber('5522220028')).toBe(true)
    expect(isValidAccessionNumber('55-2222-0028')).toBe(true)
    expect(isValidAccessionNumber('55-2222-002')).toBe(false)
    expect(isValidAccessionNumber('55-2222-00288')).toBe(false)
    expect(isValidAccessionNumber('55-2222-00A8')).toBe(false)
  })

  it('accepts an unchanged accession number as it is, and requires 10 digits once edited', () => {
    expect(isValidAccessionNumberEdit('ABC-123', 'ABC-123')).toBe(true)
    expect(isValidAccessionNumberEdit('123', 'ABC-123')).toBe(false)
    expect(isValidAccessionNumberEdit('5522220028', 'ABC-123')).toBe(true)
    expect(isValidAccessionNumberEdit('', 'ABC-123')).toBe(true)
    expect(isValidAccessionNumberEdit('', undefined)).toBe(true)
  })

  it('keeps only digits', () => {
    expect(digitsOnly('1a2-3 ')).toBe('123')
    expect(digitsOnly('abc')).toBe('')
    expect(digitsOnly(undefined)).toBe('')
  })

  it('validates batch IDs', () => {
    expect(isValidBatchId('')).toBe(true)
    expect(isValidBatchId(undefined)).toBe(true)
    expect(isValidBatchId('13')).toBe(true)
    expect(isValidBatchId(13)).toBe(true)
    expect(isValidBatchId('1.5')).toBe(false)
    expect(isValidBatchId('abc')).toBe(false)
  })
})

describe('Record edit validation', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    const store = useBcrosDocuments()
    store.documentRecord = {
      consumerDocumentId: '10012345',
      consumerIdentifier: 'BC1234567',
      documentClass: 'CORP',
      documentType: 'CORR'
    } as any
  })

  it('is invalid when the accession number or batch ID is invalid', () => {
    const store = useBcrosDocuments()
    store.scanningDetailsSnapshot = { accessionNumber: '' } as any
    store.scanningDetails = { accessionNumber: '5522220028', batchId: '13' } as any
    expect(useDocuments().isValidRecordEdit.value).toBe(true)

    store.scanningDetails = { accessionNumber: '552222', batchId: '13' } as any
    expect(useDocuments().isValidRecordEdit.value).toBe(false)

    store.scanningDetails = { accessionNumber: '5522220028', batchId: '1.5' } as any
    expect(useDocuments().isValidRecordEdit.value).toBe(false)
  })

  it('does not block saving when an existing accession number is left unchanged', () => {
    const store = useBcrosDocuments()
    store.scanningDetailsSnapshot = { accessionNumber: 'LEGACY-1' } as any
    store.scanningDetails = { accessionNumber: 'LEGACY-1' } as any
    expect(useDocuments().isValidRecordEdit.value).toBe(true)
  })
})

describe('EditScanning accession number input', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    const store = useBcrosDocuments()
    store.scanningDetails = { scanDateTime: '2024-01-01T00:00:00+00:00', accessionNumber: '' } as any
    store.scanningDetailsSnapshot = { ...store.scanningDetails } as any
  })

  it('shows an existing accession number as it is', () => {
    const store = useBcrosDocuments()
    store.scanningDetails.accessionNumber = 'LEGACY-1'
    const wrapper = mount(EditScanning, { global: { plugins: [mockedI18n] } })
    const input = wrapper.find('input[data-cy="accession-number-input"]')
    expect((input.element as HTMLInputElement).value).toBe('LEGACY-1')
    wrapper.unmount()
  })

  it('shows an existing 10 digit accession number as dd-dddd-dddd', () => {
    const store = useBcrosDocuments()
    store.scanningDetails.accessionNumber = '5522220028'
    const wrapper = mount(EditScanning, { global: { plugins: [mockedI18n] } })
    const input = wrapper.find('input[data-cy="accession-number-input"]')
    expect((input.element as HTMLInputElement).value).toBe('55-2222-0028')
    // Formatting for display does not change the stored value
    expect(store.scanningDetails.accessionNumber).toBe('5522220028')
    wrapper.unmount()
  })

  it('formats the value while typing and stores it without dashes', async () => {
    const wrapper = mount(EditScanning, { global: { plugins: [mockedI18n] } })
    const input = wrapper.find('input[data-cy="accession-number-input"]')

    await input.setValue('111')
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('11-1')

    await input.setValue('11-11111')
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('11-1111-1')

    await input.setValue('11-1111-1111')
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('11-1111-1111')
    expect(useBcrosDocuments().scanningDetails.accessionNumber).toBe('1111111111')

    wrapper.unmount()
  })

  it('only accepts digits in the batch number and pages to scan fields', async () => {
    const wrapper = mount(EditScanning, { global: { plugins: [mockedI18n] } })
    const store = useBcrosDocuments()

    const batch = wrapper.find('input[data-cy="batch-id-input"]')
    await batch.setValue('1a3!')
    await flushPromises()
    expect((batch.element as HTMLInputElement).value).toBe('13')
    expect(store.scanningDetails.batchId).toBe('13')

    const pages = wrapper.find('input[data-cy="page-count-input"]')
    await pages.setValue('2x')
    await flushPromises()
    expect((pages.element as HTMLInputElement).value).toBe('2')
    expect(store.scanningDetails.pageCount).toBe('2')

    wrapper.unmount()
  })
})

describe('Clearing scanning fields', () => {
  it('keeps cleared fields in the store so they are sent on save', async () => {
    setActivePinia(createPinia())
    const store = useBcrosDocuments()
    const existing = {
      createDateTime: '2025-06-09T23:02:02+00:00',
      scanDateTime: '2025-06-09T19:00:00+00:00',
      accessionNumber: '5522220028',
      batchId: '13',
      pageCount: 3
    }
    store.scanningDetails = { ...existing } as any
    store.scanningDetailsSnapshot = { ...existing } as any
    const wrapper = mount(EditScanning, { global: { plugins: [mockedI18n] } })

    for (const cy of ['accession-number-input', 'batch-id-input', 'page-count-input']) {
      await wrapper.find(`input[data-cy="${cy}"]`).setValue('')
      await flushPromises()
    }

    expect(store.scanningDetails).toMatchObject({ accessionNumber: '', batchId: '', pageCount: '' })
    // The change badge must still detect the cleared fields
    expect(wrapper.find('#updated-badge-component').exists()).toBe(true)
    wrapper.unmount()
  })
})
