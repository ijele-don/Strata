/**
 * Soroban relay client — calls CompositionRegistry.publish_snapshot()
 * with the canonical snapshot data after IPFS pinning.
 */

import {
  Keypair,
  BASE_FEE,
  TransactionBuilder,
  Operation,
  xdr,
} from '@stellar/stellar-sdk';
import { Aurora } from '@stellar/stellar-sdk';

export interface PublishParams {
  assetAddress: string;
  asOfUnix: number;
  composition: Array<[number, number]>; // [ordinal, bps]
  totalReserveUsdCents: string;         // bigint as string
  reportCid: string;
  reportHashHex: string;                // 64 hex chars
  attestorId: string;
  issuerSigHashHex: string;             // 64 hex chars
  contractId: string;
}

export class SorobanRelayClient {
  private readonly server: Aurora.Server;
  private readonly keypair: Keypair;
  private readonly networkPassphrase: string;

  constructor(horizonUrl: string, networkPassphrase: string, adminSecret: string) {
    this.server = new Aurora.Server(horizonUrl, { allowHttp: false });
    this.keypair = Keypair.fromSecret(adminSecret);
    this.networkPassphrase = networkPassphrase;
  }

  async publishSnapshot(params: PublishParams): Promise<string> {
    const account = await this.server.loadAccount(this.keypair.publicKey());

    // Build the composition map as ScMap: [{key: ScU32, val: ScU32}]
    const mapEntries = params.composition.map(([ordinal, bps]) => {
      const key = xdr.ScVal.scvU32(ordinal);
      const val = xdr.ScVal.scvU32(bps);
      return new xdr.ScMapEntry({ key, val });
    });
    const compositionMap = xdr.ScVal.scvMap(mapEntries);

    const assetAddr = this.addressVal(params.assetAddress);
    const asOfVal = xdr.ScVal.scvU64(xdr.Uint64.fromString(params.asOfUnix.toString()));
    const totalVal = this.u128Val(params.totalReserveUsdCents);
    const cidVal = xdr.ScVal.scvString(params.reportCid);
    const hashVal = xdr.ScVal.scvBytes(Buffer.from(params.reportHashHex, 'hex'));
    const attestorVal = xdr.ScVal.scvString(params.attestorId);
    const issuersigVal = xdr.ScVal.scvBytes(Buffer.from(params.issuerSigHashHex, 'hex'));

    const op = Operation.invokeHostFunction({
      func: xdr.HostFunction.hostFnInvokeContract(
        new xdr.InvokeContractArgs({
          contractAddress: this.contractAddr(params.contractId),
          functionName: 'publish_snapshot',
          args: [assetAddr, asOfVal, compositionMap, totalVal, cidVal, hashVal, attestorVal, issuersigVal],
        }),
      ),
      auth: [],
    });

    const tx = new TransactionBuilder(account, {
      fee: BASE_FEE,
      networkPassphrase: this.networkPassphrase,
    })
      .addOperation(op)
      .setTimeout(60)
      .build();

    tx.sign(this.keypair);
    const resp = await this.server.sendTransaction(tx);
    if (resp.status === 'ERROR') {
      throw new Error(`Transaction failed: ${JSON.stringify(resp.errorResultXdr)}`);
    }
    return resp.hash;
  }

  private contractAddr(id: string): xdr.ScAddress {
    const kp = Keypair.fromPublicKey(id);
    const raw = kp.rawPublicKey();
    const h = new xdr.Hash();
    Buffer.from(h).set(raw.subarray(0, 32));
    return new xdr.ScAddress({
      type: xdr.ScAddressType.scAddressTypeContract(),
      contractId: h,
    });
  }

  private addressVal(addr: string): xdr.ScVal {
    const kp = Keypair.fromPublicKey(addr);
    const raw = kp.rawPublicKey();
    const aid = new xdr.AccountId();
    aid.setAddress(addr);
    return xdr.ScVal.scvAddress(
      new xdr.ScAddress({
        type: xdr.ScAddressType.scAddressTypeAccount(),
        accountId: aid,
      }),
    );
  }

  private u128Val(value: string): xdr.ScVal {
    const n = BigInt(value);
    const hi = n >> 64n;
    const lo = n & 0xFFFFFFFFFFFFFFFFn;
    return xdr.ScVal.scvI128(
      new xdr.Int128Parts({
        hi: xdr.Int64.fromString(hi.toString()),
        lo: xdr.Uint64.fromString(lo.toString()),
      }),
    );
  }
}
