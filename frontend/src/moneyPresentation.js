// Format only fields known to hold monetary values. IDs, standings, quantities
// and skill points must not be mistaken for money or rounded as currency.
const MONEY_FIELDS = new Set([
  'amount', 'balance', 'price', 'unit_price', 'reward', 'collateral',
  'escrow', 'tax', 'tax_amount', 'broker_fee', 'fee', 'cost',
  'total_price', 'total_cost', 'average_price', 'adjusted_price',
])

export function isMoneyField(field) {
  return MONEY_FIELDS.has(field)
}

// Group the decimal representation without converting it back to Number. The
// backend can send int64 values as strings, and rounding unusual fractional
// ESI values to two digits would conceal what the snapshot actually contained.
export function formatMoney(value) {
  let text
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return '—'
    text = Object.is(value, -0) ? '-0' : String(value)
    // Number.toString can use scientific notation. Expand its shortest decimal
    // representation rather than rounding it via Intl.NumberFormat.
    if (/[eE]/.test(text)) {
      const negative = text.startsWith('-')
      const [mantissa, exponentText] = (negative ? text.slice(1) : text).toLowerCase().split('e')
      const [whole, fraction = ''] = mantissa.split('.')
      const digits = whole + fraction, point = whole.length + Number(exponentText)
      const decimal = point <= 0 ? `0.${'0'.repeat(-point)}${digits}`
        : point >= digits.length ? digits + '0'.repeat(point - digits.length)
          : `${digits.slice(0, point)}.${digits.slice(point)}`
      text = (negative ? '-' : '') + decimal
    }
  } else if (typeof value === 'string') {
    text = value.trim()
  } else return '—'
  if (!/^-?(?:\d+(?:\.\d*)?|\.\d+)$/.test(text)) return '—'
  const negative = text.startsWith('-')
  const [whole, fraction = ''] = (negative ? text.slice(1) : text).split('.')
  const integer = (whole || '0').replace(/^0+(?=\d)/, '')
  const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/g, '.')
  return `${negative ? '-' : ''}${grouped}${fraction ? `,${fraction}` : ''}`
}
