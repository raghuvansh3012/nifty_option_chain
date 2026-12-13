import os
import shutil
import glob
import pandas as pd
from datetime import datetime
from download_nifty_options import organize_into_folders, BASE_DIR, SUMMARY_FILE

def reorganize_existing_data():
    print("Starting reorganization...")
    # 1. Find all existing CSVs
    all_csvs = []
    for root, dirs, files in os.walk(BASE_DIR):
        if 'FY_' not in root:
            continue
        for file in files:
            if file.endswith('_nifty_options.csv'):
                all_csvs.append(os.path.join(root, file))
                
    if not all_csvs:
        print("No CSVs found to reorganize.")
        return
        
    print(f"Found {len(all_csvs)} files. Moving them to a temporary location...")
    
    # 2. Move to temp directory
    temp_dir = os.path.join(BASE_DIR, 'temp_reorg_csvs')
    os.makedirs(temp_dir, exist_ok=True)
    
    moved_files = []
    for path in all_csvs:
        filename = os.path.basename(path)
        dest = os.path.join(temp_dir, filename)
        shutil.move(path, dest)
        moved_files.append(dest)
        
    # 3. Delete old FY_ folders
    print("Cleaning up old folder structure...")
    for item in os.listdir(BASE_DIR):
        item_path = os.path.join(BASE_DIR, item)
        if os.path.isdir(item_path) and item.startswith('FY_'):
            shutil.rmtree(item_path)
            
    # 4. Read all data
    print("Reading data and determining actual expiries...")
    all_data = []
    for path in moved_files:
        filename = os.path.basename(path)
        date_str = filename.split('_')[0]
        try:
            trade_date = datetime.strptime(date_str, '%Y-%m-%d')
            df = pd.read_csv(path)
            all_data.append((trade_date, df))
        except Exception as e:
            print(f"Error reading {filename}: {e}")
            
    # 5. Reorganize
    print("Creating new folder structure...")
    summary_rows = organize_into_folders(BASE_DIR, all_data)
    
    # 6. Save summary
    if summary_rows:
        summary_df = pd.DataFrame(summary_rows)
        summary_df.to_csv(SUMMARY_FILE, index=False)
        print(f"Updated summary saved to {SUMMARY_FILE}")
        
    # 7. Cleanup temp
    shutil.rmtree(temp_dir)
    print("Reorganization complete! 'rayta' cleaned up successfully.")

if __name__ == '__main__':
    reorganize_existing_data()
