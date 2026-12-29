"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.putPendingChatInput = putPendingChatInput;
exports.takePendingChatInput = takePendingChatInput;
const pending = new Map();
let seq = 0;
function putPendingChatInput(input) {
    seq += 1;
    const id = `pending-${Date.now()}-${seq}`;
    pending.set(id, input);
    return id;
}
function takePendingChatInput(id) {
    if (!id) {
        return null;
    }
    const value = pending.get(id) || null;
    pending.delete(id);
    return value;
}
