import { AbilityConstant, UIAbility } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';
import { fileIo as fs } from '@kit.CoreFileKit';
import { systemDateTime } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import lsllama from 'liblsllama.so';
import { DecideResult, LoadedInfo, ProcessMemory } from 'liblsllama.so';

interface Trial {
  id: string;
  prompt: string;
}

interface Config {
  id: string;
  model: string;
  context: number;
  kvQ8: boolean;
  dropCache: boolean;
  grammar: string;
  trials: Trial[];
}

interface Sample {
  id: string;
  decision: DecideResult;
  wallMs: number;
  memory: ProcessMemory;
}

interface Measurement {
  runId: string;
  model: string;
  context: number;
  kvQ8: boolean;
  dropCache: boolean;
  extraWeightBuffers: boolean;
  baseline: ProcessMemory;
  afterLoad: ProcessMemory | null;
  loaded: LoadedInfo | null;
  loadWallMs: number;
  samples: Sample[];
  final: ProcessMemory | null;
  unloadWallMs: number;
  memoryAlerts: number[];
  backgrounded: boolean;
  error: string;
}

function now(): number {
  return systemDateTime.getUptime(systemDateTime.TimeType.ACTIVE);
}

export default class ModelProbeAbility extends UIAbility {
  private alerts: number[] = [];
  private measuring: boolean = false;
  private backgrounded: boolean = false;

  async onWindowStageCreate(stage: window.WindowStage): Promise<void> {
    AppStorage.setOrCreate('modelProbeMessage', '正在读取本机模型');
    const probeWindow = stage.getMainWindowSync();
    await probeWindow.setWindowKeepScreenOn(true);
    stage.loadContent('pages/ModelProbe', (error) => {
      if (error.code) {
        void probeWindow.setWindowKeepScreenOn(false);
        hilog.error(0, 'LS_MODEL_PROBE', 'Could not open probe page: %{public}d', error.code);
        return;
      }
      this.measuring = true;
      void this.measure().finally(() => {
        this.measuring = false;
        void probeWindow.setWindowKeepScreenOn(false);
      });
    });
  }

  onBackground(): void {
    if (this.measuring) {
      this.backgrounded = true;
      lsllama.cancel();
    }
  }

  onMemoryLevel(level: AbilityConstant.MemoryLevel): void {
    this.alerts.push(level);
    if (level === AbilityConstant.MemoryLevel.MEMORY_LEVEL_CRITICAL) {
      lsllama.cancel();
    }
  }

  private async measure(): Promise<void> {
    const folder = this.context.getApplicationContext().filesDir + '/ls-model-probe';
    const start = now();
    const output: Measurement = {
      runId: '', model: '', context: 0, kvQ8: false, dropCache: false, extraWeightBuffers: false,
      baseline: lsllama.getProcessMemory(), afterLoad: null, loaded: null, loadWallMs: -1, samples: [],
      final: null, unloadWallMs: -1, memoryAlerts: this.alerts, backgrounded: false, error: ''
    };
    try {
      const config = JSON.parse(fs.readTextSync(folder + '/probe-config.json')) as Config;
      if (!/^[a-z0-9-]{1,50}$/.test(config.id) || (config.context !== 2048 && config.context !== 4096) ||
        (config.model !== 'qwen3-1.7b-q4km.gguf' && config.model !== 'qwen3-4b-instruct-2507-q4km.gguf') ||
        config.trials.length < 1 || config.trials.length > 6) {
        throw new Error('invalid_probe_config');
      }
      output.runId = config.id;
      output.model = config.model;
      output.context = config.context;
      output.kvQ8 = config.kvQ8;
      output.dropCache = config.dropCache;
      const loading = now();
      output.loaded = await lsllama.loadModel(folder + '/' + config.model, {
        backend: 'llama', n_ctx: config.context, n_threads: 4, n_batch: 256, n_gpu_layers: 0,
        use_mmap: true, use_mlock: false, kv_cache_q8: config.kvQ8, use_extra_buffers: output.extraWeightBuffers,
        evict_file_cache: config.dropCache
      });
      output.loadWallMs = now() - loading;
      output.afterLoad = lsllama.getProcessMemory();
      this.publish(folder, 'probe-progress', output);
      AppStorage.setOrCreate('modelProbeMessage', '正在核对测试证据');
      for (const trial of config.trials) {
        if (this.backgrounded) break;
        const deciding = now();
        const result = await lsllama.decideJson(trial.prompt, config.grammar, { max_tokens: 49, temperature: 0.0 });
        output.samples.push({
          id: trial.id, decision: result, wallMs: now() - deciding, memory: lsllama.getProcessMemory()
        });
        this.publish(folder, 'probe-progress', output);
        if (result.cancelled) break;
      }
    } catch (error) {
      output.error = String(error);
      hilog.error(0, 'LS_MODEL_PROBE', 'run=%{public}s prepare or infer failed: %{public}s', output.runId, output.error);
    } finally {
      try {
        const unloading = now();
        await lsllama.unload();
        output.unloadWallMs = now() - unloading;
      } catch (error) {
        if (!output.error) output.error = String(error);
      }
      output.final = lsllama.getProcessMemory();
      output.backgrounded = this.backgrounded;
      this.publish(folder, 'probe-result', output);
      hilog.info(0, 'LS_MODEL_PROBE', 'run=%{public}s duration_ms=%{public}d error=%{public}s',
        output.runId, now() - start, output.error);
      AppStorage.setOrCreate('modelProbeMessage', output.error ? '测量中断，请查看本机日志' : '本轮测量完成');
    }
  }

  private publish(folder: string, name: string, output: Measurement): void {
    const pending = folder + '/' + name + '.writing';
    const file = fs.openSync(pending, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      fs.writeSync(file.fd, JSON.stringify(output));
    } finally {
      fs.closeSync(file);
    }
    fs.renameSync(pending, folder + '/' + name + '.json');
  }
}
