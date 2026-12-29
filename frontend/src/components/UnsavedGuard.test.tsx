import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { createMemoryRouter, Link, RouterProvider, useNavigate } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { LEAVE, UnsavedGuard } from "./UnsavedGuard";

afterEach(cleanup);

function Form() {
  const [value, setValue] = useState("");
  const nav = useNavigate();
  return (
    <>
      <UnsavedGuard dirty={value !== ""} />
      <input aria-label="값" value={value} onChange={(e) => setValue(e.target.value)} />
      <Link to="/other">다른 화면</Link>
      <button onClick={() => nav("/other", { state: LEAVE })}>확인받은 이동</button>
    </>
  );
}
function open() {
  const router = createMemoryRouter([{ path: "/", element: <Form /> }, { path: "/other", element: <p>도착</p> }]);
  render(<RouterProvider router={router} />);
}
const edit = () => fireEvent.change(screen.getByLabelText("값"), { target: { value: "a" } });

it("바꾼 것이 없으면 묻지 않는다", async () => {
  open();
  fireEvent.click(screen.getByText("다른 화면"));
  expect(await screen.findByText("도착")).toBeInTheDocument();
});

it("저장하지 않았으면 묻고, 머무르면 값이 남고, 나가기를 고르면 이동한다", async () => {
  open();
  edit();
  fireEvent.click(screen.getByText("다른 화면"));
  expect(await screen.findByRole("dialog", { name: "저장하지 않은 변경이 있어요" })).toBeInTheDocument();
  fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByLabelText("값")).toHaveValue("a");
  fireEvent.click(screen.getByText("다른 화면"));
  fireEvent.click(await screen.findByRole("button", { name: "저장하지 않고 나가기" }));
  expect(await screen.findByText("도착")).toBeInTheDocument();
});

it("창을 닫을 때도 묻고, 이미 확인받은 이동은 다시 묻지 않는다", async () => {
  open();
  const leave = () => { const e = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; };
  expect(leave()).toBe(false);
  edit();
  expect(leave()).toBe(true);
  fireEvent.click(screen.getByText("확인받은 이동"));
  expect(await screen.findByText("도착")).toBeInTheDocument();
  expect(leave()).toBe(false);
});
