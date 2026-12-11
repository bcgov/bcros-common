/** Remove display dashes from an accession number, e.g. 55-2222-0028 -> 5522220028 */
export const stripAccessionNumber = (value?: string | number | null): string =>
  String(value ?? '').replace(/-/g, '').trim()

/**
 * Format an accession number for display: a 10 digit value is shown as dd-dddd-dddd,
 * any other value is shown as it is.
 */
export const formatAccessionNumber = (value?: string | number | null): string => {
  const digits = stripAccessionNumber(value)
  return /^\d{10}$/.test(digits)
    ? `${digits.slice(0, 2)}-${digits.slice(2, 6)}-${digits.slice(6)}`
    : String(value ?? '')
}

/** Accession number is optional: when present it must be 10 digits after removing dashes. */
export const isValidAccessionNumber = (value?: string | number | null): boolean => {
  const digits = stripAccessionNumber(value)
  return !digits || /^\d{10}$/.test(digits)
}

/**
 * An existing accession number is accepted as it is; once edited, it must be empty or 10 digits.
 */
export const isValidAccessionNumberEdit = (
  value?: string | number | null,
  original?: string | number | null
): boolean => String(value ?? '') === String(original ?? '') || isValidAccessionNumber(value)

/** Batch ID is optional: when present it must be an integer. */
export const isValidBatchId = (value?: string | number | null): boolean => {
  const batchId = String(value ?? '').trim()
  return !batchId || /^\d+$/.test(batchId)
}

/**
 * Mask an accession number while it is typed: keep digits only (max 10) and insert dashes
 * as the digits fill in, e.g. 111 -> 11-1, 1111111 -> 11-1111-1, 1111111111 -> 11-1111-1111.
 */
export const maskAccessionNumber = (value?: string | number | null): string => {
  const digits = String(value ?? '').replace(/\D/g, '').slice(0, 10)
  return [digits.slice(0, 2), digits.slice(2, 6), digits.slice(6)].filter(Boolean).join('-')
}

/** Keep only the digits of a value, e.g. for number-only inputs such as batch ID and page count. */
export const digitsOnly = (value?: string | number | null): string => String(value ?? '').replace(/\D/g, '')
