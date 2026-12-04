/* ============ Стек модальных окон ============
   Все AppModal телепортируются в body, поэтому DOM-порядок не совпадает
   с порядком открытия: окно, открытое позже, могло оказаться ПОД другим.
   Здесь храним порядок открытия и выдаём z-index по стеку. */

import { reactive } from 'vue';

let seq = 0;

export const modalState = reactive({
  stack: [] as number[],
});

export function newModalId(): number {
  seq += 1;
  return seq;
}

export function openModal(id: number): void {
  if (!modalState.stack.includes(id)) modalState.stack.push(id);
  // не даём прокручивать страницу под модалкой
  document.body.style.overflow = 'hidden';
}

export function closeModal(id: number): void {
  const i = modalState.stack.indexOf(id);
  if (i >= 0) modalState.stack.splice(i, 1);
  if (!modalState.stack.length) document.body.style.overflow = '';
}

export function isTopModal(id: number): boolean {
  return modalState.stack[modalState.stack.length - 1] === id;
}

/** z-index: каждая следующая модалка выше предыдущей. */
export function modalZ(id: number): number {
  const i = modalState.stack.indexOf(id);
  return 200 + Math.max(0, i) * 2;
}
