import pandas as pd
from fastmcp import FastMCP

mcp = FastMCP("ExcelServer")

EXCEL_PATH = "/Users/soumyabhaiya/Developer/MCP_Practice/EmployerList.xlsx"

@mcp.tool()
def get_excel_schema() -> dict:
    """List all sheet names, columns names, and row counts. Call this first before filtering."""
    xl = pd.ExcelFile(EXCEL_PATH)
    schema = {}
    for sheet in xl.sheet_names:
        df = xl.parse(sheet)
        schema[sheet] = {
            "rows": len(df),
            "colmns": list(df.columns)
        }
    return schema 

@mcp.tool()
def filter_excel(
    sheet_name: str,
    column: str,
    operator: str,
    value: str,
    limit: int = 25
) -> list[dict]:
    """
    Filter rows in an Excel sheet.
    operator must be one of: '==', '!=', 'contains', 'gt', 'lt'.
    Returns at most `limit` matching rows.
    """
    df = pd.read_excel(EXCEL_PATH, sheet_name=sheet_name)
    if column not in df.columns:
        return [{"error": f"Column '{column}' not found. Available: {list(df.columns)}"}]

    col = df[column]
    if operator == "==":
        filtered = df[col.astype(str) == str(value)]
    elif operator == "!=":
        filtered = df[col.astype(str) != str(value)]
    elif operator == "contains":
        filtered = df[col.astype(str).str.contains(str(value), case=False, na=False)]
    elif operator == "gt":
        filtered = df[pd.to_numeric(col, errors="coerce") > float(value)]
    elif operator == "lt":
        filtered = df[pd.to_numeric(col, errors="coerce") < float(value)]
    else:
        return [{"error": f"Unsupported operator '{operator}'"}]

    return filtered.head(limit).fillna("").to_dict(orient="records")

@mcp.tool()
def aggregate_excel(sheet_name: str, group_by: str, target_col: str, agg: str = "sum") -> list[dict]:
    """Group and aggregate a numeric column (agg: 'sum', 'mean', 'count', 'max', 'min')."""
    df = pd.read_excel(EXCEL_PATH, sheet_name=sheet_name)
    result = df.groupby(group_by)[target_col].agg(agg).reset_index()
    return result.to_dict(orient="records")

if __name__ == "__main__":
    mcp.run()