"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.createStore = createStore;
function createStore(initial) {
    let value = initial;
    const listeners = new Set();
    return {
        get() {
            return value;
        },
        set(next) {
            if (Object.is(next, value)) {
                return;
            }
            value = next;
            listeners.forEach((listener) => {
                try {
                    listener(value);
                }
                catch (error) {
                    // 订阅回调异常不影响其他监听者
                }
            });
        },
        subscribe(listener) {
            listeners.add(listener);
            return () => {
                listeners.delete(listener);
            };
        },
    };
}
