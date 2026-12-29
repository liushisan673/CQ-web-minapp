"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.ENV_CONFIG = void 0;
exports.getEnvConfig = getEnvConfig;
const ENV_BY_VERSION = {
    develop: {
        apiBaseUrl: 'http://127.0.0.1:8000',
        requestTimeoutMs: 15000,
        sseTimeoutMs: 120000,
        sseRetryMax: 3,
        sseRetryBaseDelayMs: 800,
        pollIntervalMs: 2000,
        devAuthEnabled: true,
    },
    trial: {
        apiBaseUrl: '',
        requestTimeoutMs: 15000,
        sseTimeoutMs: 120000,
        sseRetryMax: 3,
        sseRetryBaseDelayMs: 800,
        pollIntervalMs: 2000,
        devAuthEnabled: false,
    },
    release: {
        apiBaseUrl: '',
        requestTimeoutMs: 15000,
        sseTimeoutMs: 120000,
        sseRetryMax: 3,
        sseRetryBaseDelayMs: 800,
        pollIntervalMs: 2000,
        devAuthEnabled: false,
    },
};
function readEnvVersion() {
    try {
        const accountInfo = wx.getAccountInfoSync();
        const version = accountInfo && accountInfo.miniProgram && accountInfo.miniProgram.envVersion;
        if (version === 'trial' || version === 'release' || version === 'develop') {
            return version;
        }
    }
    catch (error) {
        // 开发者工具异常时退回 develop，避免启动中断；不输出敏感信息
    }
    return 'develop';
}
function getEnvConfig() {
    const envVersion = readEnvVersion();
    const base = ENV_BY_VERSION[envVersion];
    return {
        envVersion,
        ...base,
    };
}
exports.ENV_CONFIG = getEnvConfig();
