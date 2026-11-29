/** Where cached snapshot files live (the app data folder in the real app). Names are flat file names. */
export interface SnapshotStorage {
  read(name: string): Promise<Uint8Array | null>;
  write(name: string, bytes: Uint8Array): Promise<void>;
  remove(name: string): Promise<void>;
  list(): Promise<string[]>;
}

/** In-memory storage for tests and for running without a data folder. */
export class MemoryStorage implements SnapshotStorage {
  readonly files = new Map<string, Uint8Array>();

  async read(name: string) {
    return this.files.get(name) ?? null;
  }
  async write(name: string, bytes: Uint8Array) {
    this.files.set(name, bytes);
  }
  async remove(name: string) {
    this.files.delete(name);
  }
  async list() {
    return [...this.files.keys()];
  }
}
