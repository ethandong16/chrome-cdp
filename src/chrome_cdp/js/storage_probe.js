async (action, payload) => {
  const MAX_RECORDS_PER_STORE = 5000;

  function readWebStorage(store) {
    const out = {};
    try {
      for (let index = 0; index < store.length; index += 1) {
        const key = store.key(index);
        if (key === null || key === undefined) continue;
        out[String(key)] = String(store.getItem(key) ?? '');
      }
    } catch (_) {}
    return out;
  }

  function serializeValue(value) {
    if (value === undefined) return null;
    try {
      if (value instanceof Date) return value.toISOString();
      return JSON.parse(JSON.stringify(value));
    } catch (_) {
      try {
        return String(value);
      } catch (_) {
        return null;
      }
    }
  }

  function requestResult(request) {
    return new Promise((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error || new Error('IndexedDB request failed'));
    });
  }

  function transactionDone(tx) {
    return new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error || new Error('IndexedDB transaction failed'));
      tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
    });
  }

  async function openDatabase(name, version) {
    return new Promise((resolve, reject) => {
      let request;
      try {
        request = version ? indexedDB.open(name, version) : indexedDB.open(name);
      } catch (error) {
        reject(error);
        return;
      }
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error || new Error('IndexedDB open failed'));
    });
  }

  async function dumpIndexedDb() {
    if (!window.indexedDB || typeof indexedDB.databases !== 'function') return [];
    let infos = [];
    try {
      infos = await indexedDB.databases();
    } catch (_) {
      return [];
    }
    const result = [];
    for (const info of infos) {
      if (!info || !info.name) continue;
      let db = null;
      try {
        db = await openDatabase(info.name, undefined);
        const stores = [];
        for (const storeName of Array.from(db.objectStoreNames || [])) {
          try {
            const tx = db.transaction(storeName, 'readonly');
            const store = tx.objectStore(storeName);
            const [keys, values] = await Promise.all([
              requestResult(store.getAllKeys()),
              requestResult(store.getAll()),
            ]);
            const records = [];
            const count = Math.min(values.length, MAX_RECORDS_PER_STORE);
            for (let index = 0; index < count; index += 1) {
              records.push({
                key: serializeValue(keys[index]),
                value: serializeValue(values[index]),
              });
            }
            stores.push({
              name: storeName,
              key_path: store.keyPath === undefined ? null : store.keyPath,
              auto_increment: !!store.autoIncrement,
              records,
              truncated: values.length > count,
            });
          } catch (_) {}
        }
        result.push({ name: db.name, version: db.version, stores });
      } catch (_) {
      } finally {
        if (db) {
          try {
            db.close();
          } catch (_) {}
        }
      }
    }
    return result;
  }

  async function restoreIndexedDb(databases) {
    const list = Array.isArray(databases) ? databases : [];
    const restored = [];
    for (const dbInfo of list) {
      if (!dbInfo || !dbInfo.name) continue;
      const storeDefs = Array.isArray(dbInfo.stores) ? dbInfo.stores : [];
      const createMissing = (db) => {
        for (const storeInfo of storeDefs) {
          if (!storeInfo || !storeInfo.name) continue;
          if (db.objectStoreNames.contains(storeInfo.name)) continue;
          const options = {};
          if (storeInfo.key_path !== null && storeInfo.key_path !== undefined) {
            options.keyPath = storeInfo.key_path;
          }
          if (storeInfo.auto_increment) options.autoIncrement = true;
          db.createObjectStore(storeInfo.name, options);
        }
      };
      const openWithStores = async () => {
        const version = Number(dbInfo.version) || 1;
        const open = (value) =>
          new Promise((resolve, reject) => {
            let request;
            try {
              request = value ? indexedDB.open(dbInfo.name, value) : indexedDB.open(dbInfo.name);
            } catch (error) {
              reject(error);
              return;
            }
            request.onupgradeneeded = () => createMissing(request.result);
            request.onsuccess = () => resolve(request.result);
            request.onerror = () =>
              reject(request.error || new Error('IndexedDB open failed'));
          });
        let db;
        try {
          db = await open(version);
        } catch (_) {
          db = await open(null);
        }
        const missing = storeDefs.some(
          (item) => item && item.name && !db.objectStoreNames.contains(item.name)
        );
        if (missing) {
          const nextVersion = db.version + 1;
          db.close();
          db = await open(nextVersion);
        }
        return db;
      };
      const db = await openWithStores();
      try {
        for (const storeInfo of storeDefs) {
          if (!storeInfo || !storeInfo.name) continue;
          const tx = db.transaction(storeInfo.name, 'readwrite');
          const store = tx.objectStore(storeInfo.name);
          const records = Array.isArray(storeInfo.records) ? storeInfo.records : [];
          for (const record of records) {
            if (!record) continue;
            if (store.keyPath !== null && store.keyPath !== undefined) {
              store.put(record.value);
            } else {
              store.put(record.value, record.key);
            }
          }
          await transactionDone(tx);
        }
        restored.push({ name: db.name, records: storeDefs.reduce(
          (sum, item) => sum + (item && Array.isArray(item.records) ? item.records.length : 0),
          0
        ) });
      } finally {
        try {
          db.close();
        } catch (_) {}
      }
    }
    return restored;
  }

  if (action === 'light') {
    return {
      origin: String(location.origin || ''),
      local: readWebStorage(window.localStorage),
      session: readWebStorage(window.sessionStorage),
    };
  }

  if (action === 'full') {
    return {
      origin: String(location.origin || ''),
      local: readWebStorage(window.localStorage),
      session: readWebStorage(window.sessionStorage),
      indexeddb: await dumpIndexedDb(),
    };
  }

  if (action === 'restore') {
    const data = payload || {};
    const origin = String(location.origin || '');
    if (!origin || origin === 'null') return { ok: false, error: 'opaque page origin' };
    if (data.origin && String(data.origin) !== origin) {
      return { ok: false, error: `origin mismatch: page ${origin}, expected ${data.origin}` };
    }
    let localCount = 0;
    let sessionCount = 0;
    try {
      const local = data.local && typeof data.local === 'object' ? data.local : {};
      for (const [key, value] of Object.entries(local)) {
        window.localStorage.setItem(String(key), String(value));
        localCount += 1;
      }
      const session = data.session && typeof data.session === 'object' ? data.session : {};
      for (const [key, value] of Object.entries(session)) {
        window.sessionStorage.setItem(String(key), String(value));
        sessionCount += 1;
      }
      const restoredDb = await restoreIndexedDb(data.indexeddb || []);
      return {
        ok: true,
        origin,
        local_count: localCount,
        session_count: sessionCount,
        indexeddb: restoredDb,
      };
    } catch (error) {
      return { ok: false, error: String(error && error.message ? error.message : error) };
    }
  }

  return { ok: false, error: 'unknown storage probe action' };
}
