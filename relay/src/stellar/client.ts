/**
 * Soroban relay client — calls CompositionRegistry.publish_snapshot()
 * with the canonical snapshot data after IPFS pinning.
 */

import {
  Address,
  BASE_FEE,
  Contract,
  Keypair,
  TransactionBuilder,
  rpc,
  xdr,
} from '@stellar/stellar-sdk';

export interface PublishParams {
  assetAddress: string;
  asOfUnix: number;
  composition: Array<[number, number]>; // [ordinal, bps]
  totalReserveUsdCents: string;         // bigint as string
  maxSingleCustodianBps: number;
  bridgeExposureBps: number;
  reportCid: string;
  reportHashHex: string;                // 64 hex chars
  attestorId: string;
  attestorSigHex: string;               // 128 hex chars (64-byte Ed25519 sig)
  issuerSigHashHex: string;             // 64 hex chars
  contractId: string;
}

export function splitU128(value: string): { hi: bigint; lo: bigint } {
  const n = BigInt(value);
  if (n < 0n) {
    throw new RangeError(`u128 value must be non-negative, got ${value}`);
  }
  const hi = n >> 64n;
  const lo = n & 0xFFFFFFFFFFFFFFFFn;
  return { hi, lo };
}

export class SorobanRelayClient {
  private readonly server: rpc.Server;
  private readonly keypair: Keypair;
  private readonly networkPassphrase: string;

  constructor(rpcUrl: string, networkPassphrase: string, adminSecret: string) {
    this.server = new rpc.Server(rpcUrl, {
      allowHttp: rpcUrl.startsWith('http://'),
    });
    this.keypair = Keypair.fromSecret(adminSecret);
    this.networkPassphrase = networkPassphrase;
  }

  async publishSnapshot(params: PublishParams): Promise<string> {
    const account = await this.server.getAccount(this.keypair.publicKey());

    // Build the composition map as ScMap: [{key: ScU32, val: ScU32}]
    const mapEntries = params.composition.map(([ordinal, bps]) => {
      const key = xdr.ScVal.scvU32(ordinal);
      const val = xdr.ScVal.scvU32(bps);
      return new xdr.ScMapEntry({ key, val });
    });
    const compositionMap = xdr.ScVal.scvMap(mapEntries);

    const assetAddr = Address.fromString(params.assetAddress).toScVal();
    const asOfVal = xdr.ScVal.scvU64(xdr.Uint64.fromString(params.asOfUnix.toString()));
    const totalVal = this.u128Val(params.totalReserveUsdCents);
    // RiskMetrics struct serialized as ScMap with keys sorted alphabetically
    const riskMetricsVal = xdr.ScVal.scvMap([
      new xdr.ScMapEntry({
        key: xdr.ScVal.scvSymbol('bridge_exposure_bps'),
        val: xdr.ScVal.scvU32(params.bridgeExposureBps),
      }),
      new xdr.ScMapEntry({
        key: xdr.ScVal.scvSymbol('max_single_custodian_bps'),
        val: xdr.ScVal.scvU32(params.maxSingleCustodianBps),
      }),
    ]);
    const cidVal = xdr.ScVal.scvString(params.reportCid);
    const hashVal = xdr.ScVal.scvBytes(Buffer.from(params.reportHashHex, 'hex'));
    const attestorVal = xdr.ScVal.scvString(params.attestorId);
    const attestorSigVal = xdr.ScVal.scvBytes(
      Buffer.from(params.attestorSigHex || '0'.repeat(128), 'hex'),
    );
    const issuerSigVal = xdr.ScVal.scvBytes(Buffer.from(params.issuerSigHashHex, 'hex'));

    const contract = new Contract(params.contractId);
    const op = contract.call(
      'publish_snapshot',
      assetAddr,
      asOfVal,
      compositionMap,
      totalVal,
      riskMetricsVal,
      cidVal,
      hashVal,
      attestorVal,
      attestorSigVal,
      issuerSigVal,
    );

    const tx = new TransactionBuilder(account, {
      fee: BASE_FEE,
      networkPassphrase: this.networkPassphrase,
    })
      .addOperation(op)
      .setTimeout(60)
      .build();

    const prepared = await this.server.prepareTransaction(tx);
    prepared.sign(this.keypair);
    const resp = await this.server.sendTransaction(prepared);
    if (resp.status === 'ERROR') {
      throw new Error(`Transaction failed: ${JSON.stringify(resp.errorResult?.toXDR('base64'))}`);
    }
    return resp.hash;
  }

  private u128Val(value: string): xdr.ScVal {
    const { hi, lo } = splitU128(value);
    return xdr.ScVal.scvU128(
      new xdr.UInt128Parts({
        hi: xdr.Uint64.fromString(hi.toString()),
        lo: xdr.Uint64.fromString(lo.toString()),
      }),
    );
  }
}
