/**
 * 环境配置（集中维护，业务代码不硬编码地址与超时参数）。
 * 生产/体验环境接口地址未确认前置空，请求时明确报错，不指向未确认域名。
 */
export interface EnvConfig {
  envVersion: string;
  apiBaseUrl: string;
  requestTimeoutMs: number;
  sseTimeoutMs: number;
  sseRetryMax: number;
  sseRetryBaseDelayMs: number;
  pollIntervalMs: number;
  devAuthEnabled: boolean;
}

type MiniProgramEnvVersion = 'develop' | 'trial' | 'release';

const ENV_BY_VERSION: Record<MiniProgramEnvVersion, Omit<EnvConfig, 'envVersion'>> = {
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

function readEnvVersion(): MiniProgramEnvVersion {
  try {
    const accountInfo = wx.getAccountInfoSync();
    const version = accountInfo && accountInfo.miniProgram && accountInfo.miniProgram.envVersion;
    if (version === 'trial' || version === 'release' || version === 'develop') {
      return version;
    }
  } catch (error) {
    // 开发者工具异常时退回 develop，避免启动中断；不输出敏感信息
  }
  return 'develop';
}

export function getEnvConfig(): EnvConfig {
  const envVersion = readEnvVersion();
  const base = ENV_BY_VERSION[envVersion];
  return {
    envVersion,
    ...base,
  };
}

export const ENV_CONFIG: EnvConfig = getEnvConfig();
