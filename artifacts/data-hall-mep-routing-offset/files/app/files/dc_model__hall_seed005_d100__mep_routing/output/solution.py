# -*- coding: utf-8 -*-
import sys, os
import ifcopenshell
def main():
    model = ifcopenshell.file(schema="IFC4")
    out = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    model.write(out)
if __name__ == "__main__":
    main()
