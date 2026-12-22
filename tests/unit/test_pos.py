from useful_blockchain.types import Block
import pytest
from pos_helpers import build_pos_chain

from useful_blockchain.blockchain import BlockChain
from useful_blockchain.consensus.factory import create_consensus
from useful_blockchain.consensus.pos import ProofOfStake
from useful_blockchain.signature import SignatureManager
from useful_blockchain.types import AppSettings, ConsensusSettings, PosSettings


def test_proposer_rotation(pos_setup):
    _, _, instances, _ = pos_setup
    pos = next(iter(instances.values()))
    proposers = {pos.select_proposer(slot) for slot in range(1, 20)}
    assert len(proposers) >= 2


def test_only_proposer_can_prepare(pos_setup):
    _, _, instances, _ = pos_setup
    proposer_id = "validator-a"
    pos_a = instances[proposer_id]
    bc = BlockChain(enable_signature=True, consensus=pos_a)
    slot1_proposer = pos_a.select_proposer(1)
    if slot1_proposer == proposer_id:
        block = bc.add_new_block(["x"], ["y"])
        assert block["block_header"]["validator_id"] == proposer_id
    else:
        with pytest.raises(ValueError, match="Not proposer"):
            bc.add_new_block(["x"], ["y"])


def test_stake_reward_on_block_added(pos_setup):
    _, _, instances, settings = pos_setup
    pos = instances["validator-a"]
    initial = pos.validators["validator-a"]
    block = {
        "block_header": {"validator_id": "validator-a"},
        "block_index": 1,
    }
    pos.on_block_added(block)
    assert pos.validators["validator-a"] == initial + settings.block_reward


def test_reject_unknown_validator(pos_setup):
    _, _, instances, _ = pos_setup
    pos = next(iter(instances.values()))
    fake_block = {
        "block_index": 1,
        "block_item": "2024-01-01 00:00:00",
        "block_header": {
            "prev_hash": "0" * 64,
            "tran_hash": "f" * 64,
            "consensus_type": "pos",
            "validator_id": "unknown",
            "slot": 1,
        },
        "tran_body": {"input_data": ["a"], "output_data": ["b"]},
        "tran_counter": 2,
        "signature": "00",
        "public_key": "invalid",
    }
    result = pos.validate_block(fake_block, [])
    assert result.valid is False


def test_compute_validators_from_chain_applies_rewards(pos_setup):
    # Given: genesis_stakes と報酬付きブロック1件
    # When: compute_validators_from_chain を呼ぶ
    # Then: 提案者のステークに block_reward が加算される
    validators, _, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=1)
    proposer = chain[0]["block_header"]["validator_id"]

    result = ProofOfStake.compute_validators_from_chain(
        chain, genesis_stakes, settings
    )
    assert result[proposer] == genesis_stakes[proposer] + settings.block_reward
    for vid, stake in genesis_stakes.items():
        if vid != proposer:
            assert result[vid] == stake


def test_compute_validators_from_chain_empty_chain(pos_setup):
    # Given: 空チェーン
    # When: compute_validators_from_chain を呼ぶ
    # Then: genesis_stakes と同一
    validators, _, _, settings = pos_setup
    genesis_stakes = dict(validators)
    result = ProofOfStake.compute_validators_from_chain([], genesis_stakes, settings)
    assert result == genesis_stakes


def test_validate_chain_with_genesis_stakes_accepts_valid_chain(pos_setup):
    # Given: 正しい PoS チェーン
    # When: validate_chain_with_genesis_stakes で検証
    # Then: True
    validators, _, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=3)
    pos = next(iter(instances.values()))
    assert pos.validate_chain_with_genesis_stakes(chain, genesis_stakes) is True


def test_validate_chain_with_genesis_stakes_rejects_wrong_proposer(pos_setup):
    # Given: 不正 proposer のブロックを含むチェーン
    # When: validate_chain_with_genesis_stakes で検証
    # Then: False
    validators, _, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=1)
    pos = next(iter(instances.values()))
    actual_proposer = chain[0]["block_header"]["validator_id"]
    wrong_proposer = (
        "validator-b" if actual_proposer == "validator-a" else "validator-a"
    )
    bad_block = dict(chain[0])
    bad_block["block_header"] = dict(chain[0]["block_header"])
    bad_block["block_header"]["validator_id"] = wrong_proposer
    assert pos.validate_chain_with_genesis_stakes([bad_block], genesis_stakes) is False


def test_sync_validators_from_chain_matches_compute(pos_setup):
    # Given: 複数ブロックのチェーン
    # When: sync_validators_from_chain を呼ぶ
    # Then: compute_validators_from_chain と一致
    validators, _, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=2)
    pos = instances["validator-a"]
    pos.sync_validators_from_chain(chain, genesis_stakes)
    expected = ProofOfStake.compute_validators_from_chain(
        chain, genesis_stakes, settings
    )
    assert pos.validators == expected


def test_select_canonical_chain_uses_genesis_stakes_for_validation(pos_setup):
    # Given: ローカルが遅れている PoS（validators は genesis のみ）
    # When: 長いチェーンを genesis_stakes 付きで比較
    # Then: 長いチェーンが正規として選ばれる
    validators, managers, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    long_chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=2)
    short_chain = long_chain[:1]
    pos = ProofOfStake(settings)
    for v_id, stake in genesis_stakes.items():
        pos.register_validator(
            v_id, stake, managers[v_id].export_public_key().decode("utf-8")
        )
    selected = pos.select_canonical_chain(
        [short_chain, long_chain], genesis_stakes=genesis_stakes
    )
    assert selected == long_chain


def test_select_proposer_rejects_zero_total_stake():
    # Given: 非空だが合計ステークが 0 のバリデータ集合
    # When: select_proposer を呼ぶ
    # Then: ZeroDivisionError ではなく ValueError
    pos = ProofOfStake(PosSettings(min_stake=100, block_reward=10))
    for stake_map in ({"validator-a": 0}, {"validator-a": 200, "validator-b": -200}):
        with pytest.raises(ValueError, match="Total stake must be positive"):
            pos.select_proposer(1, stake_map)


def test_validate_block_returns_invalid_for_zero_total_stake(pos_setup):
    # Given: 合計ステークが 0 の validators_at_state と形式上のブロック
    # When: validate_block を呼ぶ
    # Then: 例外ではなく invalid が返る
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {
        "block_header": {
            "consensus_type": "pos",
            "validator_id": "validator-a",
            "slot": 1,
            "prev_hash": "0" * 64,
            "tran_hash": "f" * 64,
        },
        "tran_body": {"input_data": [], "output_data": []},
    }
    zero_stakes = {"validator-a": 200, "validator-b": -200}
    result = pos.validate_block(block, [], validators_at_state=zero_stakes)
    assert result.valid is False
    assert result.reason == "total stake must be positive"


def test_compute_validators_from_chain_rejects_invalid_genesis_stakes():
    # Given: 非正または min_stake 未満の genesis_stakes
    # When: compute_validators_from_chain を呼ぶ
    # Then: ValueError で早期に拒否する
    settings = PosSettings(min_stake=100, block_reward=10)
    for stakes in (
        {"validator-a": 99},
        {"validator-a": 0},
        {"validator-a": -100},
        {"validator-a": True},
        {"validator-a": 100.5},
    ):
        with pytest.raises(ValueError, match="Genesis stake"):
            ProofOfStake.compute_validators_from_chain([], stakes, settings)
    strict = PosSettings(min_stake=0, block_reward=10)
    with pytest.raises(ValueError, match="Genesis stake"):
        ProofOfStake.compute_validators_from_chain([], {"validator-a": 0}, strict)


def test_validate_chain_with_genesis_stakes_rejects_invalid_genesis_stakes(pos_setup):
    # Given: 不正な genesis_stakes
    # When: validate_chain_with_genesis_stakes を呼ぶ
    # Then: False ではなく ValueError で早期に拒否する
    _, _, instances, settings = pos_setup
    pos = next(iter(instances.values()))
    with pytest.raises(ValueError, match="Genesis stake"):
        pos.validate_chain_with_genesis_stakes([], {"validator-a": 0})


def test_validate_block_returns_invalid_for_missing_tran_body(pos_setup):
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {"block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": 1, "prev_hash": "0" * 64}}
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"


def test_validate_block_returns_invalid_for_non_int_slot(pos_setup):
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {
        "block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": "abc", "prev_hash": "0" * 64},
        "tran_body": {"input_data": [], "output_data": []},
    }
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"


def test_validate_block_returns_invalid_for_empty_validators():
    pos = ProofOfStake(PosSettings(min_stake=100, block_reward=10))
    block = {
        "block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": 1, "prev_hash": "0" * 64},
        "tran_body": {"input_data": [], "output_data": []},
    }
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "no validators registered"


def test_validate_block_returns_invalid_for_missing_prev_hash(pos_setup):
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {
        "block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": 1},
        "tran_body": {"input_data": [], "output_data": []},
    }
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"


def test_validate_block_returns_invalid_for_missing_tran_hash(pos_setup):
    # Given: tran_hash を欠くブロック（hash 比較行に到達する経路）
    # When: validate_block を呼ぶ
    # Then: 例外ではなく invalid が返る
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {
        "block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": 1, "prev_hash": "0" * 64},
        "tran_body": {"input_data": [], "output_data": []},
    }
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"


def test_validate_block_returns_invalid_for_non_dict_tran_body(pos_setup):
    # Given: tran_body が非 dict のブロック
    # When: validate_block を呼ぶ
    # Then: 例外ではなく invalid が返る
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {
        "block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": 1, "prev_hash": "0" * 64},
        "tran_body": "junk",
    }
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"


def test_validate_block_returns_invalid_for_bool_slot(pos_setup):
    # Given: slot が bool のブロック（bool は int のサブクラス）
    # When: validate_block を呼ぶ
    # Then: invalid が返る
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {
        "block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": True, "prev_hash": "0" * 64},
        "tran_body": {"input_data": [], "output_data": []},
    }
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"


def test_validate_block_returns_invalid_for_negative_slot(pos_setup):
    # Given: slot が負数のブロック
    # When: validate_block を呼ぶ
    # Then: invalid が返る
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    block = {
        "block_header": {"consensus_type": "pos", "validator_id": "validator-a", "slot": -1, "prev_hash": "0" * 64},
        "tran_body": {"input_data": [], "output_data": []},
    }
    result = pos.validate_block(block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"


def test_select_canonical_chain_tiebreak_is_deterministic(pos_setup):
    # Given: 同長・同重みでチップの異なる 2 つの有効チェーン
    # When: 到着順を変えて select_canonical_chain を呼ぶ
    # Then: 常にチップハッシュ辞書順で最大のチェーンが選ばれる
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    pos._is_chain_valid = lambda chain: True  # type: ignore[method-assign]

    def make_chain(tip_hash: str) -> list[Block]:
        return [
            {
                "block_index": 1,
                "block_header": {"consensus_type": "pos", "tran_hash": tip_hash},
                "tran_body": {"input_data": [], "output_data": []},
            }
        ]

    chain_a = make_chain("a" * 64)
    chain_b = make_chain("b" * 64)
    selected_ab = pos.select_canonical_chain([chain_a, chain_b])
    selected_ba = pos.select_canonical_chain([chain_b, chain_a])
    assert selected_ab == selected_ba
    assert selected_ab[0]["block_header"]["tran_hash"] == "b" * 64

def test_select_canonical_chain_tiebreak_is_deterministic_with_genesis_stakes(
    pos_setup,
):
    # Given: genesis_stakes ありの経路で同長・同重み・チップの異なる 2 つの有効チェーン
    # When: 到着順を変えて select_canonical_chain を呼ぶ
    # Then: 常にチップハッシュ辞書順で最大のチェーンが選ばれる
    validators, _, _, settings = pos_setup
    genesis_stakes = dict(validators)
    pos = ProofOfStake(settings)
    pos._is_chain_valid = lambda chain: True  # type: ignore[method-assign]
    pos.validate_chain_with_genesis_stakes = (  # type: ignore[method-assign]
        lambda chain, genesis_stakes, genesis_prev_hash=None: True
    )

    def make_chain(tip_hash: str) -> list[Block]:
        return [
            {
                "block_index": 1,
                "block_header": {
                    "consensus_type": "pos",
                    "tran_hash": tip_hash,
                    "prev_hash": "0" * 64,
                },
                "tran_body": {"input_data": [], "output_data": []},
            }
        ]

    chain_a = make_chain("a" * 64)
    chain_b = make_chain("b" * 64)
    selected_ab = pos.select_canonical_chain(
        [chain_a, chain_b], genesis_stakes=genesis_stakes
    )
    selected_ba = pos.select_canonical_chain(
        [chain_b, chain_a], genesis_stakes=genesis_stakes
    )
    assert selected_ab == selected_ba
    assert selected_ab[0]["block_header"]["tran_hash"] == "b" * 64

def test_select_canonical_chain_tolerates_none_block_header(pos_setup):
    # Given: block_header が None のブロックをチップに持つ有効チェーン
    # When: select_canonical_chain を呼ぶ
    # Then: AttributeError にならず空文字チップとして扱われる
    _, _, instances, _ = pos_setup
    pos = instances["validator-a"]
    pos._is_chain_valid = lambda chain: True  # type: ignore[method-assign]

    chain_none = [
        {
            "block_index": 1,
            "block_header": None,
            "tran_body": {"input_data": [], "output_data": []},
        }
    ]
    chain_a = [
        {
            "block_index": 1,
            "block_header": {"consensus_type": "pos", "tran_hash": "a" * 64},
            "tran_body": {"input_data": [], "output_data": []},
        }
    ]
    selected = pos.select_canonical_chain([chain_none, chain_a])
    assert selected == chain_a
    selected_none_first = pos.select_canonical_chain([chain_a, chain_none])
    assert selected_none_first == chain_a


def test_validate_block_rejects_slot_not_matching_height(pos_setup):
    # Given: slot がブロック高（len(chain) + 1）と一致しないブロック
    # When: validate_block を呼ぶ
    # Then: invalid が返る
    validators, _, instances, _ = pos_setup
    pos = next(iter(instances.values()))
    fake_block = {
        "block_index": 1,
        "block_item": "2024-01-01 00:00:00",
        "block_header": {
            "prev_hash": "0" * 64,
            "tran_hash": "f" * 64,
            "consensus_type": "pos",
            "validator_id": next(iter(validators)),
            "slot": 5,
        },
        "tran_body": {"input_data": ["a"], "output_data": ["b"]},
        "tran_counter": 2,
        "signature": "00",
        "public_key": "invalid",
    }
    result = pos.validate_block(fake_block, [])
    assert result.valid is False
    assert result.reason == "slot does not match block height"

def test_validate_block_rejects_non_integer_slot_without_error(pos_setup):
    # Given: slot が整数以外のブロック
    # When: validate_block を呼ぶ
    # Then: 例外ではなく invalid が返る
    validators, _, instances, _ = pos_setup
    pos = next(iter(instances.values()))
    base_block = {
        "block_index": 1,
        "block_item": "2024-01-01 00:00:00",
        "block_header": {
            "prev_hash": "0" * 64,
            "tran_hash": "f" * 64,
            "consensus_type": "pos",
            "validator_id": next(iter(validators)),
        },
        "tran_body": {"input_data": ["a"], "output_data": ["b"]},
        "tran_counter": 2,
        "signature": "00",
        "public_key": "invalid",
    }
    for invalid_slot in ["abc", 1.5, True, []]:
        block = dict(base_block)
        block["block_header"] = dict(base_block["block_header"])
        block["block_header"]["slot"] = invalid_slot
        result = pos.validate_block(block, [])
        assert result.valid is False
        assert result.reason == "missing PoS fields"

def test_validate_block_accepts_slot_matching_height(pos_setup):
    # Given: slot がブロック高と一致するブロック
    # When: validate_block を呼ぶ
    # Then: slot チェックを通過し、以降の検証（ proposer 検証）に進む
    validators, _, instances, _ = pos_setup
    pos = next(iter(instances.values()))
    fake_block = {
        "block_index": 1,
        "block_item": "2024-01-01 00:00:00",
        "block_header": {
            "prev_hash": "0" * 64,
            "tran_hash": "f" * 64,
            "consensus_type": "pos",
            "validator_id": next(iter(validators)),
            "slot": 1,
        },
        "tran_body": {"input_data": ["a"], "output_data": ["b"]},
        "tran_counter": 2,
        "signature": "00",
        "public_key": "invalid",
    }
    result = pos.validate_block(fake_block, [])
    assert result.valid is False
    assert result.reason != "slot does not match block height"
    assert result.reason != "invalid slot"


def test_validate_block_rejects_public_key_not_bound_to_validator(pos_setup):
    # Given: 登録済み validator_id だが他人の公開鍵を埋め込んだブロック
    # When: validate_block を呼ぶ
    # Then: invalid が返る
    validators, managers, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=1)
    block = chain[0]
    pos = next(iter(instances.values()))
    proposer = block["block_header"]["validator_id"]
    other_id = next(vid for vid in validators if vid != proposer)
    tampered = dict(block)
    tampered["public_key"] = managers[other_id].export_public_key().decode("utf-8")
    result = pos.validate_block(tampered, [])
    assert result.valid is False
    assert result.reason == "public key does not match validator_id"

def test_validate_block_rejects_unregistered_public_key(pos_setup):
    # Given: バリデータは登録済みだが公開鍵が未登録の検証器
    # When: validate_block を呼ぶ
    # Then: invalid が返る
    validators, _, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=1)
    pos = ProofOfStake(settings)
    for v_id, stake in genesis_stakes.items():
        pos.register_validator(v_id, stake)
    result = pos.validate_block(chain[0], [])
    assert result.valid is False
    assert result.reason == "validator public key not registered"

def test_replace_chain_preserves_registered_public_keys(pos_setup):
    # Given: 公開鍵が登録された検証器と有効な PoS チェーン
    # When: replace_chain でチェーンを同期した後に validate_block を呼ぶ
    # Then: 鍵登録が消えておらず検証が引き続き成功する
    validators, _, instances, settings = pos_setup
    genesis_stakes = dict(validators)
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=1)
    verifier = instances["validator-a"]
    bc = BlockChain(enable_signature=True, consensus=verifier)
    assert bc.replace_chain(chain, genesis_stakes=genesis_stakes) is True
    result = verifier.validate_block(chain[0], [])
    assert result.valid is True


def test_malformed_slot_rejected_without_exception(pos_setup):
    _, _, instances, _ = pos_setup
    pos = next(iter(instances.values()))
    fake_block = {
        "block_index": 1,
        "block_item": "2024-01-01 00:00:00",
        "block_header": {
            "prev_hash": "0" * 64,
            "tran_hash": "f" * 64,
            "consensus_type": "pos",
            "validator_id": "validator-a",
            "slot": "abc",
        },
        "tran_body": {"input_data": ["a"], "output_data": ["b"]},
        "tran_counter": 2,
        "signature": "00",
        "public_key": "invalid",
    }
    result = pos.validate_block(fake_block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"

def test_infinite_slot_rejected_without_exception(pos_setup):
    _, _, instances, _ = pos_setup
    pos = next(iter(instances.values()))
    fake_block = {
        "block_index": 1,
        "block_item": "2024-01-01 00:00:00",
        "block_header": {
            "prev_hash": "0" * 64,
            "tran_hash": "f" * 64,
            "consensus_type": "pos",
            "validator_id": "validator-a",
            "slot": float("inf"),
        },
        "tran_body": {"input_data": ["a"], "output_data": ["b"]},
        "tran_counter": 2,
        "signature": "00",
        "public_key": "invalid",
    }
    result = pos.validate_block(fake_block, [])
    assert result.valid is False
    assert result.reason == "missing PoS fields"



@pytest.mark.parametrize("block", [{}, {"block_header": None}, {"block_header": {}}])
def test_compute_validators_from_chain_tolerates_missing_validator_header(block):
    validators = {"validator-a": 200}
    result = ProofOfStake.compute_validators_from_chain([block], validators, PosSettings())
    assert result == validators
    assert result is not validators


def test_prepare_block_ignores_local_registration_when_genesis_is_known():
    # ローカルな登録ステークが genesis と異なっても生成と検証の提案者は一致する。
    settings = PosSettings(min_stake=100, block_reward=10)
    genesis_stakes = {"validator-a": 100, "validator-b": 130}
    manager = SignatureManager()
    manager.generate_key_pair()
    pos = create_consensus(
        AppSettings(consensus=ConsensusSettings(type="pos", pos=settings)),
        node_validator_id="validator-a",
        signature_manager=manager,
        genesis_stakes=genesis_stakes,
    )
    assert isinstance(pos, ProofOfStake)
    pos.register_validator("validator-b", 1000)
    assert pos.select_proposer(1) == "validator-b"  # ローカル状態は誤った提案者を選ぶ

    blockchain = BlockChain(enable_signature=True, consensus=pos)
    block = blockchain.add_new_block(["in"], ["out"])
    assert block["block_header"]["validator_id"] == "validator-a"
    assert pos.validators["validator-b"] == 1000  # 生成でキャッシュを書き換えない
    assert pos.genesis_stakes == genesis_stakes

    verifier = ProofOfStake(settings)
    verifier.register_validator(
        "validator-a", 100, manager.export_public_key().decode("utf-8")
    )
    verifier.register_validator("validator-b", 130)
    assert verifier.validate_chain_with_genesis_stakes(blockchain.chain, genesis_stakes)


def test_prepare_block_rejects_local_only_proposer():
    # ローカルキャッシュでは当選しても genesis ベースでは当選しないノードを拒否する。
    settings = PosSettings(min_stake=100, block_reward=10)
    genesis_stakes = {"validator-a": 100, "validator-b": 130}
    manager = SignatureManager()
    manager.generate_key_pair()
    pos = ProofOfStake(
        settings,
        node_validator_id="validator-b",
        signature_manager=manager,
        genesis_stakes=genesis_stakes,
    )
    for validator_id, stake in genesis_stakes.items():
        pos.register_validator(validator_id, stake)
    pos.register_validator("validator-b", 1000)
    assert pos.select_proposer(1) == "validator-b"

    blockchain = BlockChain(enable_signature=True, consensus=pos)
    with pytest.raises(ValueError, match="Not proposer for slot 1: expected validator-a"):
        blockchain.add_new_block(["in"], ["out"])
    assert blockchain.chain == []


def test_prepare_block_replays_rewards_even_if_local_stakes_are_stale(pos_setup):
    # スロット1の報酬でスロット2の当選者が変わる場合も再計算して生成する。
    genesis_stakes, managers, instances, settings = pos_setup
    chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=1)
    assert chain[0]["block_header"]["validator_id"] == "validator-b"
    canonical_stakes = ProofOfStake.compute_validators_from_chain(
        chain, genesis_stakes, settings
    )
    assert canonical_stakes["validator-b"] == genesis_stakes["validator-b"] + settings.block_reward
    assert instances["validator-a"].select_proposer(2, canonical_stakes) == "validator-b"

    pos = ProofOfStake(
        settings,
        node_validator_id="validator-b",
        signature_manager=managers["validator-b"],
        genesis_stakes=genesis_stakes,
    )
    for validator_id, stake in genesis_stakes.items():
        pos.register_validator(
            validator_id, stake, managers[validator_id].export_public_key().decode("utf-8")
        )
    assert pos.select_proposer(2) == "validator-a"  # 報酬未反映の古いローカル状態

    blockchain = BlockChain(enable_signature=True, consensus=pos)
    blockchain.chain = list(chain)
    block = blockchain.add_new_block(["in-2"], ["out-2"])
    assert block["block_header"]["validator_id"] == "validator-b"
    assert blockchain.verify_chain(genesis_stakes=genesis_stakes).valid


def test_prepare_block_ignores_orphan_reward_after_chain_reorganization(pos_setup):
    # 再編後に旧チェーンの報酬がキャッシュに混ざっても提案者選出には使わない。
    genesis_stakes, managers, instances, settings = pos_setup
    old_chain = build_pos_chain(genesis_stakes, instances, settings, num_blocks=3)
    assert old_chain[-1]["block_header"]["validator_id"] == "validator-a"

    # 1ブロック目は共通で、2ブロック目だけ異なる有効なフォークを構築する。
    fork_proposer = instances["validator-b"]
    fork_proposer.sync_validators_from_chain(old_chain[:1], genesis_stakes)
    fork_blockchain = BlockChain(enable_signature=True, consensus=fork_proposer)
    fork_blockchain.chain = list(old_chain[:1])
    fork_blockchain.add_new_block(["fork-in"], ["fork-out"])
    fork_chain = fork_blockchain.chain
    assert fork_chain[1]["block_header"]["tran_hash"] != old_chain[1]["block_header"]["tran_hash"]

    pos = ProofOfStake(
        settings,
        node_validator_id="validator-a",
        signature_manager=managers["validator-a"],
        genesis_stakes=genesis_stakes,
    )
    for validator_id, stake in genesis_stakes.items():
        pos.register_validator(
            validator_id, stake, managers[validator_id].export_public_key().decode("utf-8")
        )
    blockchain = BlockChain(enable_signature=True, consensus=pos)
    assert blockchain.replace_chain(old_chain, genesis_stakes=genesis_stakes)
    assert blockchain.replace_chain(fork_chain, genesis_stakes=genesis_stakes)

    canonical_stakes = ProofOfStake.compute_validators_from_chain(
        fork_chain, genesis_stakes, settings
    )
    assert pos.validators == canonical_stakes  # replace_chain の再同期は維持する
    pos.on_block_added(old_chain[-1])  # 再編で除外されたブロックの報酬が混入
    assert pos.validators != canonical_stakes
    assert pos.select_proposer(3) == "validator-b"
    assert pos.select_proposer(3, canonical_stakes) == "validator-a"

    block = blockchain.add_new_block(["after-fork"], ["ok"])
    assert block["block_header"]["validator_id"] == "validator-a"
    assert blockchain.verify_chain(genesis_stakes=genesis_stakes).valid
