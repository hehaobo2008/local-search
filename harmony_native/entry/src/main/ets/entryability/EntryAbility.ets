import { LocalRepositoryService } from '../services/LocalRepositoryService';
import { OnDeviceAIEngine } from '../services/OnDeviceAIEngine';
import { SearchUiProbe } from '../services/SearchUiProbe';
import { LocalSearchMemory } from '../services/LocalSearchMemory';
import { ImportBackgroundGuard } from '../services/ImportBackgroundGuard';
import { SearchRuntimeBudget } from '../services/SearchRuntimeBudget';
import { AbilityConstant, ConfigurationConstant, Configuration, UIAbility, Want } from '@kit.AbilityKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { window } from '@kit.ArkUI';

const DOMAIN = 0x0000;

export default class EntryAbility extends UIAbility {
  private mainWindow: window.Window | null = null;
  private importProbe: SearchUiProbe = new SearchUiProbe();
  private startedAt: number = 0;

  // In-process instrumentation uses the same service owners as Index. These
  // methods are not Want/IPC commands and cannot import external payloads.
  public getForegroundImportRepository(): LocalRepositoryService { return LocalRepositoryService.getInstance(); }
  public getForegroundImportAI(): OnDeviceAIEngine { return OnDeviceAIEngine.getInstance(); }
  public getForegroundSearchMemory(): LocalSearchMemory { return LocalSearchMemory.getInstance(); }
  public beginImportProbe(): void { this.importProbe.start(-100); }
  public endImportProbe(): void { this.importProbe.finish('foreground_import'); }

  private updateSafeInsets(): void {
    if (!this.mainWindow) return;
    try {
    const system = this.mainWindow.getWindowAvoidArea(window.AvoidAreaType.TYPE_SYSTEM);
    const cutout = this.mainWindow.getWindowAvoidArea(window.AvoidAreaType.TYPE_CUTOUT);
    const navigation = this.mainWindow.getWindowAvoidArea(window.AvoidAreaType.TYPE_NAVIGATION_INDICATOR);
    const ui = this.mainWindow.getUIContext();
    AppStorage.setOrCreate('safeTopInset', ui.px2vp(Math.max(system.topRect.height, cutout.topRect.height)));
    AppStorage.setOrCreate('safeBottomInset', ui.px2vp(Math.max(system.bottomRect.height, navigation.bottomRect.height)));
    } catch (_) {
      hilog.warn(DOMAIN, 'HCS', 'Safe area information is temporarily unavailable');
    }
  }

  onCreate(want: Want, launchParam: AbilityConstant.LaunchParam): void {
    this.startedAt = Date.now();
    AppStorage.setOrCreate('hcsForeground', true);
    AppStorage.setOrCreate('systemDarkMode', this.context.config.colorMode === ConfigurationConstant.ColorMode.COLOR_MODE_DARK);
    this.context.getApplicationContext().setColorMode(ConfigurationConstant.ColorMode.COLOR_MODE_NOT_SET);
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onCreate');
  }

  onDestroy(): void {
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onDestroy');
  }

  async onWindowStageCreate(windowStage: window.WindowStage): Promise<void> {
    // Main window is created, set main page for this ability
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onWindowStageCreate');

    this.mainWindow = windowStage.getMainWindowSync();
    await this.mainWindow.setWindowLayoutFullScreen(true);
    try { await this.mainWindow.setWindowSystemBarProperties({ statusBarColor: '#00000000', navigationBarColor: '#00000000', statusBarContentColor: '#1A2438', navigationBarContentColor: '#1A2438' }); } catch (_) { /* Desktop windows do not expose phone system bars. */ }
    this.updateSafeInsets();
    this.mainWindow.on('avoidAreaChange', () => { this.updateSafeInsets(); });
    this.mainWindow.on('windowSizeChange', () => { this.updateSafeInsets(); });

    windowStage.loadContent('pages/Index', (err) => {
      if (err.code) {
        hilog.error(DOMAIN, 'testTag', 'Failed to load the content. Cause: %{public}s', JSON.stringify(err));
        return;
      }
      hilog.info(DOMAIN, 'testTag', 'Succeeded in loading the content.');
      hilog.info(DOMAIN, 'LS_OFFLINE', 'ability_to_first_page_ms=%{public}d', Date.now() - this.startedAt);
    });
  }

  onWindowStageDestroy(): void {
    if (this.mainWindow) { this.mainWindow.off('avoidAreaChange'); this.mainWindow.off('windowSizeChange'); this.mainWindow = null; }
    // Main window is destroyed, release UI related resources
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onWindowStageDestroy');
  }

  onForeground(): void {
    ImportBackgroundGuard.getInstance().setForeground(true);
    AppStorage.setOrCreate('hcsForeground', true);
    // Ability has brought to foreground
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onForeground');
  }

  onConfigurationUpdate(config: Configuration): void {
    AppStorage.setOrCreate('systemDarkMode', config.colorMode === ConfigurationConstant.ColorMode.COLOR_MODE_DARK);
  }
  onMemoryLevel(level: AbilityConstant.MemoryLevel): void {
    if (level === AbilityConstant.MemoryLevel.MEMORY_LEVEL_LOW) {
      SearchRuntimeBudget.getInstance().onMemoryWarning('low');
    } else if (level === AbilityConstant.MemoryLevel.MEMORY_LEVEL_CRITICAL) {
      SearchRuntimeBudget.getInstance().onMemoryWarning('critical');
    }
    const previous = AppStorage.get<number>('hcsMemoryPressure') || 0;
    AppStorage.setOrCreate('hcsMemoryPressure', previous + 1);
  }

  onBackground(): void {
    ImportBackgroundGuard.getInstance().setForeground(false);
    AppStorage.setOrCreate('hcsForeground', false);
    if (AppStorage.get<boolean>('hcsConsentGranted') === true) {
      LocalRepositoryService.getInstance().checkpoint().catch(() => { hilog.error(DOMAIN, 'HCS', 'Repository persistence failed'); });
    }
    // Ability has back to background
    hilog.info(DOMAIN, 'testTag', '%{public}s', 'Ability onBackground');
  }
}
