// SPDX-License-Identifier: MIT
pragma solidity ^0.8.0;
contract MockProvider {
    struct ValidatedPrice { address token; uint256 min; uint256 max; uint256 timestamp; address provider; }
    function getOraclePrice(address token, bytes memory data) external view returns (ValidatedPrice memory) {
        (uint256 mn, uint256 mx) = abi.decode(data, (uint256, uint256));
        return ValidatedPrice(token, mn, mx, block.timestamp, address(this));
    }
    function shouldAdjustTimestamp() external pure returns (bool) { return false; }
    function isChainlinkOnChainProvider() external pure returns (bool) { return true; }
    function isAtomicProvider() external pure returns (bool) { return false; }
}
