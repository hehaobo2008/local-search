import { systemDateTime } from '@kit.BasicServicesKit';

// Wall-clock changes must not extend a search deadline.
export function searchNow(): number {
  return systemDateTime.getUptime(systemDateTime.TimeType.STARTUP, false);
}
