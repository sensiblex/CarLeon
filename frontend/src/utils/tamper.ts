import type { Block } from '../types'

export interface TamperMutation {
  value: string
  label: string
  hint: string
}

export const TAMPER_MUTATIONS: TamperMutation[] = [
  { value: 'tx_status', label: 'Изменить статус записи', hint: 'status меняется, хэши остаются старыми' },
  { value: 'tx_deal_id', label: 'Изменить ID сделки в записи', hint: 'deal_id меняется, хэши остаются старыми' },
  { value: 'tx_content_hash', label: 'Подменить хэш содержимого записи', hint: 'content_hash заменяется нулями' },
  { value: 'block_hash', label: 'Подменить хэш блока', hint: 'hash блока заменяется нулями' },
  { value: 'previous_hash', label: 'Подменить ссылку на предыдущий блок', hint: 'previous_hash заменяется нулями' },
  { value: 'index', label: 'Изменить индекс блока', hint: 'index увеличивается на 1' },
]

/** Возвращает копию блока с внесённой подделкой. Оригинал не меняется. */
export function applyTamper(block: Block, mutation: string): Block {
  const copy: Block = JSON.parse(JSON.stringify(block))
  const tx = copy.transactions[0]
  switch (mutation) {
    case 'tx_status':
      if (tx) tx.status = (tx.status + 1) % 10
      break
    case 'tx_deal_id':
      if (tx) tx.deal_id = `${tx.deal_id}-tampered`
      break
    case 'tx_content_hash':
      if (tx) tx.content_hash = '0'.repeat(64)
      break
    case 'block_hash':
      copy.hash = '0'.repeat(64)
      break
    case 'previous_hash':
      copy.previous_hash = '0'.repeat(64)
      break
    case 'index':
      copy.index += 1
      break
    default:
      break
  }
  return copy
}
