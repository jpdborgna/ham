// Loads the library under test: $ETH_DFU, else $REPO/lib/eth-dfu.js (REPO default: ~/src/config.meshcore.io).
import path from 'node:path';
import os from 'node:os';
import { pathToFileURL } from 'node:url';

export const LIB_PATH = process.env.ETH_DFU
  || path.join(process.env.REPO || path.join(os.homedir(), 'src/config.meshcore.io'), 'lib/eth-dfu.js');
export const lib = await import(pathToFileURL(LIB_PATH).href);
export const { readDfuPackage, ethDfuUpload, hciPacket, EthDfuError } = lib;
export const blob = (buf, name) => Object.assign(new Blob([buf]), name ? { name } : {});
