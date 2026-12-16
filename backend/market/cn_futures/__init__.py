"""商品期货（SHFE/DCE/CZCE/INE/GFEX）日线与主力连续。

存储布局沿用 ``futures/{venue}/klines/1d/{raw}.parquet``（存储层零改动），
主力连续另存 ``futures/{venue}/main/{product}.parquet``。
"""
