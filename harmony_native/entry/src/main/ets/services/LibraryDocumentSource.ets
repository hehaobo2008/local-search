import { DocumentEntity, IndexingTask } from '../models/DomainModels';

// Only visible library rows are created, even during a large import.
export class LibraryDocumentSource implements IDataSource {
  private items: DocumentEntity[] = [];
  private listeners: DataChangeListener[] = [];
  private revisions: Map<string, string> = new Map<string, string>();
  totalCount(): number { return this.items.length; }
  getData(index: number): DocumentEntity { return this.items[index]; }
  registerDataChangeListener(listener: DataChangeListener): void { this.listeners.push(listener); }
  unregisterDataChangeListener(listener: DataChangeListener): void {
    this.listeners = this.listeners.filter((item: DataChangeListener) => item !== listener);
  }
  key(doc: DocumentEntity): string { return doc.id + ':' + (this.revisions.get(doc.id) || ''); }
  replace(items: DocumentEntity[], tasks: IndexingTask[]): void {
    this.items = items;
    this.revisions.clear();
    for (const doc of items) {
      const task = tasks.find((item: IndexingTask) => item.docId === doc.id);
      this.revisions.set(doc.id, [doc.title, doc.indexStatus, doc.accessibilityStatus, doc.isLatestVersion,
        task ? task.stage : '', task ? task.progressPercent : 0, task ? task.stageDescription : ''].join('|'));
    }
    for (const listener of this.listeners) listener.onDataReloaded();
  }
}
