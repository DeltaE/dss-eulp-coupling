from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import building_list

# building_assignment given (pipeline_config.yaml): the caller's list takes the place of the draw
if building_list.given():
    building_list.assign()
else:
    runpy.run_path(str(Path(__file__).with_name("select_representatives_impl.py")), run_name="__main__")
