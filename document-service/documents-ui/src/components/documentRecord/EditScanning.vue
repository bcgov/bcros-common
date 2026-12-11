<script setup lang="ts">
import {
  digitsOnly,
  formatAccessionNumber,
  isValidAccessionNumberEdit,
  isValidBatchId,
  maskAccessionNumber,
  stripAccessionNumber
} from '~/utils/scanningHelper'

const { scanningDetails, scanningDetailsSnapshot, validateRecordEdit } = storeToRefs(useBcrosDocuments())
const hasScanningDetails = computed(() => {
  return !!scanningDetailsSnapshot.value?.scanDateTime
})

const scannedDate = computed(() => {
  return formatToReadableDate(scanningDetails.value?.scanDateTime, true)
})

/**
 * The existing accession number is shown as dd-dddd-dddd if it has 10 digits, otherwise as it is.
 * Once edited, the input is masked as dd-dddd-dddd while typing, and the store keeps the digits only
 * (the format sent to the API).
 */
const accessionNumberInput = ref(formatAccessionNumber(scanningDetails.value?.accessionNumber))
watch(() => scanningDetails.value?.accessionNumber, (value) => {
  if (stripAccessionNumber(value) !== stripAccessionNumber(accessionNumberInput.value)) {
    accessionNumberInput.value = formatAccessionNumber(value)
  }
})
const onAccessionNumberInput = async (value: string) => {
  // Set the raw value first so the input re-renders even when the masked value is unchanged
  // (e.g. a letter or an 11th digit was typed and must be removed).
  accessionNumberInput.value = value
  await nextTick()
  accessionNumberInput.value = maskAccessionNumber(value)
  scanningDetails.value.accessionNumber = stripAccessionNumber(accessionNumberInput.value)
}

/** Restrict a number-only scanning field (batch ID, page count) to digits while typing. */
const onDigitsInput = async (field: 'batchId' | 'pageCount', value: string) => {
  // Set the raw value first so the input re-renders even when the filtered value is unchanged.
  scanningDetails.value[field] = value as never
  await nextTick()
  scanningDetails.value[field] = digitsOnly(value) as never
}

const hasAccessionNumberError = computed(() =>
  validateRecordEdit.value && !isValidAccessionNumberEdit(
    scanningDetails.value?.accessionNumber,
    scanningDetailsSnapshot.value?.accessionNumber
  )
)
const hasBatchIdError = computed(() =>
  validateRecordEdit.value && !isValidBatchId(scanningDetails.value?.batchId)
)
</script>

<template>
  <FormWrapper
    name="document-scanning-form"
    class="pl-7"
  >
    <template #label>
      <h3>{{ $t('scanningDetails.title') }}</h3>
      <HasChangesBadge
        :baseline="scanningDetailsSnapshot"
        :current-state="scanningDetails"
      />
    </template>

    <template #form>
      <div class="grid grid-flow-row auto-rows-max">
        <UFormGroup
          :label="$t('scanningDetails.accessionNumber')"
          :error="hasAccessionNumberError && $t('scanningDetails.accessionNumberError')"
        >
          <UInput
            :model-value="accessionNumberInput"
            type="text"
            :disabled="!hasScanningDetails"
            :placeholder="$t('scanningDetails.accessionNumberPlaceholder')"
            inputmode="numeric"
            data-cy="accession-number-input"
            @update:model-value="onAccessionNumberInput"
          />
        </UFormGroup>

        <div class="grid grid-cols-4 gap-5 mt-3">
          <div class="col-span-2">
            <UFormGroup
              class="mt-3"
              :label="$t('scanningDetails.batchId')"
              :error="hasBatchIdError && $t('scanningDetails.batchIdError')"
            >
              <UInput
                :model-value="scanningDetails.batchId"
                type="text"
                inputmode="numeric"
                :disabled="!hasScanningDetails"
                :placeholder="$t('scanningDetails.batchIdPlaceholder')"
                data-cy="batch-id-input"
                @update:model-value="onDigitsInput('batchId', $event)"
              />
            </UFormGroup>
          </div>

          <div class="col-span-2">
            <UFormGroup
              class="mt-3"
              :label="$t('scanningDetails.pagesToScan')"
            >
              <UInput
                :model-value="scanningDetails.pageCount"
                type="text"
                inputmode="numeric"
                :placeholder="$t('scanningDetails.pagesToScanPlaceholder')"
                data-cy="page-count-input"
                @update:model-value="onDigitsInput('pageCount', $event)"
              />
            </UFormGroup>
          </div>
        </div>
        <UFormGroup
          class="mt-3"
          :label="$t('scanningDetails.scannedDate')"
        >
          <UInput
            v-model="scannedDate"
            :placeholder="$t('scanningDetails.scannedDate')"
            :disabled="!hasScanningDetails"
            readonly
            :ui="{ base: 'border-b-[2px] border-dotted'}"
          />
        </UFormGroup>
      </div>
    </template>
  </FormWrapper>
</template>
