/** 轻量全局 store（get/set/subscribe），不引入重型状态库 */
type Listener<T> = (value: T) => void;

export interface Store<T> {
  get(): T;
  set(next: T): void;
  subscribe(listener: Listener<T>): () => void;
}

export function createStore<T>(initial: T): Store<T> {
  let value = initial;
  const listeners = new Set<Listener<T>>();
  return {
    get() {
      return value;
    },
    set(next: T) {
      if (Object.is(next, value)) {
        return;
      }
      value = next;
      listeners.forEach((listener) => {
        try {
          listener(value);
        } catch (error) {
          // 订阅回调异常不影响其他监听者
        }
      });
    },
    subscribe(listener: Listener<T>) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
