/**
 * Deep sorting is enabled by default at the user's request. The local
 * preference persists opt-out. Finite budgets remain for diagnostic callers;
 * product searches wait for completion or the user's fast-mode action.
 */
export class SearchExperimentConfig {
  public static readonly CE_WINDOW: number = 28;
  public static readonly CE_ALPHA: number = 0.5;
  public static readonly CE_PAIR_TIMEOUT_MS: number = 5000;
  public static readonly CE_TOTAL_TIMEOUT_MS: number = 4000;
  private static ceRerankEnabled: boolean = true;

  public static isCeRerankEnabled(): boolean {
    return SearchExperimentConfig.ceRerankEnabled;
  }

  public static setCeRerankEnabled(enabled: boolean): void {
    SearchExperimentConfig.ceRerankEnabled = enabled;
  }
}
