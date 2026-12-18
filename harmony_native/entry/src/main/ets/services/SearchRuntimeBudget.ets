// 检索服务层运行时预算与内存告警入口。
// 默认上下文取 Nova 实测决定：Qwen3-1.7B / 2048 token / Q8_0 KV。SAG2 决策 <50 token 预算保留；
// 内存压力入口由 EntryAbility.onMemoryLevel 调用（交总规划师联调）。

export type MemoryPressureLevel = 'normal' | 'moderate' | 'low' | 'critical';

export class SearchRuntimeBudget {
  public static readonly CONTEXT_TOKEN_BUDGET: number = 2048;
  public static readonly DECISION_TOKEN_BUDGET: number = 50;
  public static readonly ANSWER_RESERVE_TOKENS: number = 256;
  private static instance: SearchRuntimeBudget;
  private pressure: MemoryPressureLevel = 'normal';
  private fastMode: boolean = false;

  public static getInstance(): SearchRuntimeBudget {
    if (!SearchRuntimeBudget.instance) SearchRuntimeBudget.instance = new SearchRuntimeBudget();
    return SearchRuntimeBudget.instance;
  }

  // 服务层内存告警入口：低/关键内存切换快速模式（跳过或缩短流式总结）。
  public onMemoryWarning(level: MemoryPressureLevel): void {
    this.pressure = level;
    this.fastMode = level === 'low' || level === 'critical';
  }

  public level(): MemoryPressureLevel { return this.pressure; }
  public isFastMode(): boolean { return this.fastMode; }
  public reset(): void { this.pressure = 'normal'; this.fastMode = false; }

  public canFit(usedTokens: number, addTokens: number, budget: number = SearchRuntimeBudget.CONTEXT_TOKEN_BUDGET): boolean {
    return usedTokens + addTokens + SearchRuntimeBudget.ANSWER_RESERVE_TOKENS <= budget;
  }
}