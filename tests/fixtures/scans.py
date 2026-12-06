import numpy as np


def scan(path, offset=0):
    ex = [250, 270, 290, 310, 330, 350, 370]
    em = np.arange(250, 701)
    signal = np.full((len(em), len(ex)), 2.0 + offset)
    signal[:, ex.index(350)] += 18 * np.exp(-(((em - 403) / 8) ** 2))
    with path.open("w", encoding="utf-8") as file:
        file.write("Cary Eclipse\n," + ",".join(f"s_EX_{value}.00" for value in ex) + "\n")
        file.write("," + ",".join(map(str, ex)) + "\n")
        np.savetxt(file, np.column_stack((em, signal)), fmt="%.9f", delimiter=",")
        file.write(
            "\nEx. Slit (nm) 10\nEm. Slit (nm) 10\nPMT voltage (V) Medium\n"
            "Excitation filter Auto\nEmission filter Auto\nCorrected spectra OFF\nStop (nm) 700\n"
        )
    return path
